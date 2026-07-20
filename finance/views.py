import csv
import json
from datetime import timedelta
from decimal import Decimal, ROUND_UP
from calendar import monthrange
from collections import defaultdict
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth import logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import UserCreationForm
from django.contrib.auth.models import User
from django.contrib.auth.views import PasswordChangeView
from django.core import signing
from django.core.paginator import Paginator
from django.db import transaction as db_transaction
from django.db.models import Case, Count, DecimalField, Q, Sum, Value, When
from django.db.models.functions import TruncMonth
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse_lazy
from django.utils import timezone

from .forms import (
    AccountDeleteForm,
    AccountPinForgotForm,
    AccountPinResetForm,
    AccountPinForm,
    AccountForm,
    BudgetForm,
    CardAccountForm,
    CategoryForm,
    BeneficiaryForm,
    BankAccountEditForm,
    GoalContributionForm,
    GoalForm,
    INDIAN_BANK_NAMES,
    INDIAN_BANK_DOMAINS,
    INDIAN_BANK_OPTIONS,
    LoanPaymentForm,
    LoanAutopayForm,
    LoanRequestForm,
    PaymentRequestApprovalForm,
    PaymentRequestForm,
    ProfileForm,
    QRPaymentForm,
    SavingsJarForm,
    SavingsJarDepositForm,
    SavingsJarWithdrawForm,
    TransactionForm,
    TransferForm,
    UserForm,
)
from .models import (
    Account,
    Beneficiary,
    Budget,
    Category,
    Goal,
    Loan,
    LoanEMISchedule,
    LoanPayment,
    LoanType,
    Notification,
    PaymentRequest,
    Profile,
    SavingsJar,
    SavingsJarEntry,
    Transaction,
)
from .services import (
    approve_loan,
    create_loan_application,
    evaluate_eligibility,
    record_loan_payment,
    reject_loan,
    seed_default_loan_types,
)


def _currency(value):
    return f"${value:,.2f}"


def _normalize_bank_username(bank_name):
    return "".join((bank_name or "").lower().split())


def _is_bank_user(user):
    return bool(getattr(user, "is_authenticated", False) and getattr(user, "email", "").endswith("@finova.bank"))


def _bank_name_for_user(user):
    if not _is_bank_user(user):
        return ""
    if user.first_name:
        return user.first_name
    username = _normalize_bank_username(user.username)
    for bank_name in INDIAN_BANK_NAMES:
        if _normalize_bank_username(bank_name) == username:
            return bank_name
    return user.username.replace("_", " ").title()


def _bank_user_for_name(bank_name):
    if not bank_name:
        return None
    username = _normalize_bank_username(bank_name)
    return User.objects.filter(username=username, email__endswith="@finova.bank").first()


def _loan_requested_bank_name(loan):
    if loan.disbursement_account and loan.disbursement_account.bank_name:
        return loan.disbursement_account.bank_name
    return (loan.disbursement_bank_name or "").strip()


def _bank_customer_queryset():
    return User.objects.exclude(email__endswith="@finova.bank").filter(is_superuser=False).order_by("username")


def _build_bank_profile_context(user, profile, user_form, profile_form):
    bank_name = _bank_name_for_user(user)
    bank_accounts = Account.objects.filter(bank_name=bank_name).select_related("user")
    bank_loans = Loan.objects.filter(
        Q(disbursement_bank_name=bank_name) | Q(disbursement_account__bank_name=bank_name)
    ).select_related("user", "loan_type", "disbursement_account")
    pending_loans = bank_loans.filter(status=Loan.STATUS_PENDING).order_by("-created_at")[:6]
    active_loans = bank_loans.filter(status=Loan.STATUS_ACTIVE)
    customers = _bank_customer_queryset().filter(
        Q(accounts__bank_name=bank_name) | Q(loans__disbursement_bank_name=bank_name) | Q(loans__disbursement_account__bank_name=bank_name)
    ).distinct()
    recent_notifications = Notification.objects.filter(user=user)[:6]

    return {
        "active_page": "profile",
        "bank_workspace": True,
        "bank_name": bank_name,
        "profile": profile,
        "user_form": user_form,
        "profile_form": profile_form,
        "recent_notifications": recent_notifications,
        "bank_profile_summary": {
            "customers": customers.count(),
            "linked_accounts": bank_accounts.count(),
            "managed_balance": bank_accounts.aggregate(total=Sum("balance"))["total"] or Decimal("0.00"),
            "pending_loans": pending_loans.count(),
            "active_loans": active_loans.count(),
            "autopay_loans": active_loans.filter(auto_pay_enabled=True).count(),
        },
        "recent_customer_accounts": bank_accounts.order_by("-created_at")[:6],
        "pending_bank_loans": pending_loans,
    }


def _profile_instance_for_user(user):
    profile = getattr(user, "profile", None)
    if profile:
        return profile
    return Profile(user=user)


def _ensure_bank_users():
    for bank_name in INDIAN_BANK_NAMES:
        username = _normalize_bank_username(bank_name)
        user, created = User.objects.get_or_create(
            username=username,
            defaults={
                "first_name": bank_name,
                "last_name": "Bank",
                "email": f"{username}@finova.bank",
                "is_active": True,
            },
        )
        if created:
            user.set_password(f"{username}@123")
            user.save()


def _month_window(months=6):
    today = timezone.localdate().replace(day=1)
    values = []
    for idx in range(months - 1, -1, -1):
        base = today - timedelta(days=idx * 30)
        values.append(base.replace(day=1))
    return values


def _parse_month_key(month_key):
    try:
        year_str, month_str = month_key.split("-")
        year = int(year_str)
        month = int(month_str)
        if month < 1 or month > 12:
            return None
        return year, month
    except (TypeError, ValueError):
        return None


def _apply_transaction_to_account(tx_obj, reverse=False):
    if not tx_obj.account:
        return
    signed = tx_obj.amount if tx_obj.type == Transaction.TYPE_INCOME else -tx_obj.amount
    if reverse:
        signed = -signed
    tx_obj.account.balance = (tx_obj.account.balance or Decimal("0")) + signed
    tx_obj.account.save(update_fields=["balance"])


def _resolve_transaction_category(form, user):
    category = form.cleaned_data.get("category")
    if category:
        return category

    new_name = (form.cleaned_data.get("new_category_name") or "").strip()
    if not new_name:
        return None
    icon = (form.cleaned_data.get("new_category_icon") or "").strip() or "fa-receipt"
    color = (form.cleaned_data.get("new_category_color") or "").strip() or "bg-sky-500"
    category, _ = Category.objects.get_or_create(
        user=user,
        name=new_name,
        defaults={"icon": icon, "color": color},
    )
    return category


def _bank_logo_url(bank_name):
    if not bank_name:
        return ""
    domain = INDIAN_BANK_DOMAINS.get(bank_name, "rbi.org.in")
    return f"https://www.google.com/s2/favicons?domain={domain}&sz=64"


def _get_unlocked_account_ids(request):
    raw_ids = request.session.get("unlocked_account_ids", [])
    return {int(value) for value in raw_ids if str(value).isdigit()}


def _avatar_url(user):
    profile = getattr(user, "profile", None)
    if profile and profile.avatar:
        try:
            return profile.avatar.url
        except ValueError:
            return ""
    return ""


def _display_name(user):
    profile = getattr(user, "profile", None)
    if profile and profile.qr_display_name:
        return profile.qr_display_name
    return user.get_full_name().strip() or user.username


def _notify(user, title, message, level=Notification.TYPE_INFO):
    return Notification.objects.create(user=user, title=title, message=message, level=level)


def _build_bank_dashboard_context(user):
    bank_name = _bank_name_for_user(user)
    today = timezone.localdate()
    month_start = today.replace(day=1)
    bank_accounts = Account.objects.filter(bank_name=bank_name).select_related("user").order_by("-created_at")
    customer_ids = set(bank_accounts.values_list("user_id", flat=True))
    disbursed_loans = Loan.objects.filter(
        Q(disbursement_bank_name=bank_name) | Q(disbursement_account__bank_name=bank_name)
    ).select_related("user", "loan_type", "disbursement_account")
    customer_ids.update(disbursed_loans.values_list("user_id", flat=True))
    customers = User.objects.filter(id__in=customer_ids).order_by("username")
    bank_transactions = Transaction.objects.filter(account__bank_name=bank_name).select_related("user", "account", "category")
    payment_requests = PaymentRequest.objects.filter(
        Q(recipient_account__bank_name=bank_name) | Q(approved_from_account__bank_name=bank_name)
    ).select_related("requester", "payer", "recipient_account", "approved_from_account")

    active_loans = disbursed_loans.filter(status=Loan.STATUS_ACTIVE)
    autopay_loans = active_loans.filter(auto_pay_enabled=True)
    overdue_loans = active_loans.filter(next_due_date__isnull=False, next_due_date__lt=today)
    due_this_week_loans = active_loans.filter(
        next_due_date__isnull=False,
        next_due_date__gte=today,
        next_due_date__lte=today + timedelta(days=7),
    )

    managed_balance = bank_accounts.aggregate(total=Sum("balance"))["total"] or Decimal("0.00")
    loan_book_total = disbursed_loans.aggregate(total=Sum("amount"))["total"] or Decimal("0.00")
    total_collections = disbursed_loans.aggregate(total=Sum("total_paid"))["total"] or Decimal("0.00")
    today_tx_total = bank_transactions.filter(date=today).aggregate(total=Sum("amount"))["total"] or Decimal("0.00")
    monthly_tx_total = (
        bank_transactions.filter(date__gte=month_start).aggregate(total=Sum("amount"))["total"] or Decimal("0.00")
    )
    income_total = bank_transactions.filter(type=Transaction.TYPE_INCOME).aggregate(total=Sum("amount"))["total"] or Decimal(
        "0.00"
    )
    expense_total = bank_transactions.filter(type=Transaction.TYPE_EXPENSE).aggregate(total=Sum("amount"))["total"] or Decimal(
        "0.00"
    )

    customer_rows = []
    for customer in customers:
        customer_account_qs = bank_accounts.filter(user=customer)
        customer_loan_qs = disbursed_loans.filter(user=customer)
        customer_balance = customer_account_qs.aggregate(total=Sum("balance"))["total"] or Decimal("0.00")
        customer_loan_total = customer_loan_qs.aggregate(total=Sum("amount"))["total"] or Decimal("0.00")
        customer_rows.append(
            {
                "user": customer,
                "accounts": customer_account_qs.count(),
                "balance": customer_balance,
                "loan_count": customer_loan_qs.count(),
                "loan_total": customer_loan_total,
                "autopay_loans": customer_loan_qs.filter(auto_pay_enabled=True, status=Loan.STATUS_ACTIVE).count(),
            }
        )

    customer_rows.sort(key=lambda row: (row["balance"], row["loan_total"]), reverse=True)

    account_type_labels = dict(Account.TYPE_CHOICES)
    account_mix = []
    for row in bank_accounts.values("type").annotate(count=Count("id"), total_balance=Sum("balance")).order_by("-count"):
        account_mix.append(
            {
                "label": account_type_labels.get(row["type"], row["type"].replace("_", " ").title()),
                "count": row["count"],
                "balance": row["total_balance"] or Decimal("0.00"),
            }
        )

    loan_status_labels = dict(Loan.STATUS_CHOICES)
    loan_status_rows = []
    for row in disbursed_loans.values("status").annotate(count=Count("id"), total_amount=Sum("amount")).order_by("-count"):
        loan_status_rows.append(
            {
                "label": loan_status_labels.get(row["status"], row["status"].title()),
                "count": row["count"],
                "total_amount": row["total_amount"] or Decimal("0.00"),
            }
        )

    operations_alerts = []
    if overdue_loans.exists():
        operations_alerts.append(
            {
                "tone": "rose",
                "title": "Overdue EMI action needed",
                "detail": f"{overdue_loans.count()} loan(s) are past due and need collections follow-up.",
            }
        )
    if due_this_week_loans.exists():
        operations_alerts.append(
            {
                "tone": "amber",
                "title": "EMIs due this week",
                "detail": f"{due_this_week_loans.count()} active loan(s) will require monitoring in the next 7 days.",
            }
        )
    pending_request_count = payment_requests.filter(status=PaymentRequest.STATUS_PENDING).count()
    if pending_request_count:
        operations_alerts.append(
            {
                "tone": "sky",
                "title": "Payment requests waiting",
                "detail": f"{pending_request_count} request(s) involving {bank_name} accounts are still pending approval.",
            }
        )

    return {
        "active_page": "dashboard",
        "bank_workspace": True,
        "bank_name": bank_name,
        "total_customers": customers.count(),
        "total_bank_accounts": bank_accounts.count(),
        "managed_balance": managed_balance,
        "loan_book_total": loan_book_total,
        "total_collections": total_collections,
        "today_tx_total": today_tx_total,
        "monthly_tx_total": monthly_tx_total,
        "income_total": income_total,
        "expense_total": expense_total,
        "active_loan_count": active_loans.count(),
        "autopay_active_count": autopay_loans.count(),
        "pending_request_count": pending_request_count,
        "overdue_loan_count": overdue_loans.count(),
        "due_this_week_count": due_this_week_loans.count(),
        "average_balance_per_customer": managed_balance / customers.count() if customers.exists() else Decimal("0.00"),
        "account_mix": account_mix,
        "loan_status_rows": loan_status_rows,
        "operations_alerts": operations_alerts,
        "recent_accounts": bank_accounts[:10],
        "recent_transactions": bank_transactions.order_by("-date", "-created_at")[:12],
        "loan_book": disbursed_loans.order_by("-created_at")[:10],
        "autopay_loans": autopay_loans.order_by("next_due_date", "-created_at")[:10],
        "customer_rows": customer_rows[:12],
        "top_customers": customer_rows[:6],
        "payment_requests": payment_requests.order_by("-created_at")[:10],
    }


def _bank_loan_rows(bank_name):
    loan_qs = (
        Loan.objects.filter(
            Q(disbursement_bank_name=bank_name) | Q(disbursement_account__bank_name=bank_name)
        )
        .select_related("user", "loan_type", "disbursement_account", "user__profile")
        .order_by("-created_at")
    )
    rows = []
    for loan in loan_qs:
        profile = getattr(loan.user, "profile", None)
        requested_bank_name = _loan_requested_bank_name(loan)
        rows.append(
            {
                "loan": loan,
                "user": loan.user,
                "profile": profile,
                "requested_bank_name": requested_bank_name,
                "borrower_name": loan.user.get_full_name().strip() or loan.user.username,
                "contact_email": loan.user.email or "-",
                "transfer_handle": profile.transfer_handle if profile and profile.transfer_handle else "-",
                "qr_display_name": profile.qr_display_name if profile and profile.qr_display_name else "-",
                "disbursement_target": loan.disbursement_account.name if loan.disbursement_account else "External account",
                "eligibility_badge": "Eligible" if loan.eligibility_status == Loan.ELIGIBILITY_ELIGIBLE else "Review required",
                "user_input_rows": [
                    {"label": key.replace("_", " ").title(), "value": value}
                    for key, value in (loan.user_inputs or {}).items()
                ],
            }
        )
    return rows


def _budget_status(user, category, amount, tx_date):
    if not category or amount is None or tx_date is None:
        return None
    budget = Budget.objects.filter(user=user, category=category, month=tx_date.month, year=tx_date.year).first()
    if not budget or budget.amount <= 0:
        return None
    spent = budget.spent_amount
    projected = spent + amount
    if projected <= budget.amount:
        return None
    return {
        "budget": budget,
        "spent": spent,
        "projected": projected,
        "over_by": projected - budget.amount,
    }


def _mark_budget_alerts(user):
    today = timezone.localdate()
    for budget in Budget.objects.filter(user=user, month=today.month, year=today.year).select_related("category"):
        if budget.amount > 0 and budget.spent_amount > budget.amount:
            exists = Notification.objects.filter(
                user=user,
                title="Budget exceeded",
                message__icontains=budget.category.name,
                created_at__date=today,
            ).exists()
            if not exists:
                _notify(
                    user,
                    "Budget exceeded",
                    f"{budget.category.name} is over budget by {_currency(budget.spent_amount - budget.amount)}.",
                    Notification.TYPE_WARNING,
                )


def _mark_goal_alerts(user):
    today = timezone.localdate()
    for goal in Goal.objects.filter(user=user):
        if goal.target_amount > 0 and goal.saved_amount >= goal.target_amount:
            exists = Notification.objects.filter(
                user=user,
                title="Goal reached",
                message__icontains=goal.name,
                created_at__date=today,
            ).exists()
            if not exists:
                _notify(user, "Goal reached", f"You reached your goal '{goal.name}'.", Notification.TYPE_SUCCESS)


def _mark_loan_alerts(user):
    today = timezone.localdate()
    for loan in Loan.objects.filter(user=user, status=Loan.STATUS_ACTIVE, next_due_date__isnull=False):
        if loan.next_due_date <= today + timedelta(days=3):
            exists = Notification.objects.filter(
                user=user,
                title="Loan payment due",
                message__icontains=loan.name,
                created_at__date=today,
            ).exists()
            if not exists:
                _notify(
                    user,
                    "Loan payment due",
                    f"{loan.name} payment of {_currency(loan.monthly_payment)} is due on {loan.next_due_date:%b %d, %Y}.",
                    Notification.TYPE_WARNING,
                )


def _advance_date(current_date, frequency):
    if frequency == SavingsJar.FREQ_WEEKLY:
        return current_date + timedelta(days=7)
    if frequency == SavingsJar.FREQ_MONTHLY:
        year = current_date.year + (1 if current_date.month == 12 else 0)
        month = 1 if current_date.month == 12 else current_date.month + 1
        day = min(current_date.day, monthrange(year, month)[1])
        return current_date.replace(year=year, month=month, day=day)
    return current_date


def _apply_auto_transfer_rules(user):
    today = timezone.localdate()
    jars = SavingsJar.objects.filter(user=user, auto_transfer_amount__gt=0).select_related("source_account")
    for jar in jars:
        if (
            not jar.source_account
            or jar.auto_transfer_frequency == SavingsJar.FREQ_NONE
            or not jar.next_auto_transfer_on
            or jar.next_auto_transfer_on > today
        ):
            continue
        transferred_total = Decimal("0.00")
        while jar.next_auto_transfer_on and jar.next_auto_transfer_on <= today and jar.source_account.balance >= jar.auto_transfer_amount:
            with db_transaction.atomic():
                jar.source_account.balance -= jar.auto_transfer_amount
                jar.source_account.save(update_fields=["balance"])
                jar.balance += jar.auto_transfer_amount
                transferred_total += jar.auto_transfer_amount
                jar.next_auto_transfer_on = _advance_date(jar.next_auto_transfer_on, jar.auto_transfer_frequency)
                jar.save(update_fields=["balance", "next_auto_transfer_on", "updated_at"])
                SavingsJarEntry.objects.create(
                    jar=jar,
                    amount=jar.auto_transfer_amount,
                    entry_type=SavingsJarEntry.TYPE_DEPOSIT,
                    account=jar.source_account,
                    note="Automatic savings transfer",
                )
        if transferred_total > 0:
            _notify(
                user,
                "Auto-transfer completed",
                f"{_currency(transferred_total)} moved into {jar.name}.",
                Notification.TYPE_SUCCESS,
            )


def _apply_loan_autopay_rules(user):
    today = timezone.localdate()
    autopay_loans = (
        Loan.objects.filter(
            user=user,
            status=Loan.STATUS_ACTIVE,
            auto_pay_enabled=True,
            next_due_date__isnull=False,
            next_due_date__lte=today,
        )
        .select_related("disbursement_account", "loan_type")
        .order_by("next_due_date", "created_at")
    )
    for loan in autopay_loans:
        source_account = loan.disbursement_account
        if not source_account:
            exists = Notification.objects.filter(
                user=user,
                title="Loan autopay skipped",
                message__icontains=loan.name,
                created_at__date=today,
            ).exists()
            if not exists:
                _notify(
                    user,
                    "Loan autopay skipped",
                    f"{loan.name} could not be auto-debited because no Finova source account is linked.",
                    Notification.TYPE_WARNING,
                )
            continue

        loan_category, _ = Category.objects.get_or_create(
            user=user,
            name="Loan Repayments",
            defaults={"icon": "fa-money-check-dollar", "color": "bg-indigo-600"},
        )
        while loan.status == Loan.STATUS_ACTIVE and loan.next_due_date and loan.next_due_date <= today:
            source_account.refresh_from_db(fields=["balance"])
            if source_account.balance < loan.monthly_payment:
                exists = Notification.objects.filter(
                    user=user,
                    title="Loan autopay failed",
                    message__icontains=loan.name,
                    created_at__date=today,
                ).exists()
                if not exists:
                    _notify(
                        user,
                        "Loan autopay failed",
                        f"{loan.name} EMI of {_currency(loan.monthly_payment)} could not be debited from {source_account.name} due to insufficient balance.",
                        Notification.TYPE_WARNING,
                    )
                break

            with db_transaction.atomic():
                source_account.balance -= loan.monthly_payment
                source_account.save(update_fields=["balance"])
                payment = record_loan_payment(loan, loan.monthly_payment)
                Transaction.objects.create(
                    user=user,
                    amount=payment.amount,
                    type=Transaction.TYPE_EXPENSE,
                    category=loan_category,
                    account=source_account,
                    description=f"Autopay EMI for {loan.name}",
                    date=payment.paid_on,
                )
            _notify(
                user,
                "Loan autopay successful",
                f"{loan.name} EMI of {_currency(payment.amount)} was auto-debited from {source_account.name}.",
                Notification.TYPE_SUCCESS,
            )
            loan.refresh_from_db(fields=["status", "next_due_date", "total_paid"])


def _apply_recurring_rules(user):
    _apply_auto_transfer_rules(user)
    _apply_loan_autopay_rules(user)


def _touch_beneficiary(user, account):
    beneficiary, _ = Beneficiary.objects.get_or_create(user=user, account=account)
    beneficiary.last_used_at = timezone.now()
    beneficiary.save(update_fields=["last_used_at"])
    return beneficiary


def _build_request_qr_payload(payment_request):
    token = signing.dumps({"payment_request_id": payment_request.id}, salt="finova-request-payment-qr")
    return (
        f"finova://request-pay?"
        f"{urlencode({'token': token, 'user': _display_name(payment_request.requester), 'account': payment_request.recipient_account.name, 'amount': payment_request.amount, 'note': payment_request.note})}"
    )


def _parse_request_payload(request):
    if request.content_type and "application/json" in request.content_type:
        try:
            return json.loads(request.body.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            return {}
    return request.POST.dict()


def _serialize_loan_type(loan_type):
    return {
        "id": loan_type.id,
        "name": loan_type.name,
        "description": loan_type.description,
        "interest_rate": float(loan_type.interest_rate),
        "max_amount": float(loan_type.max_amount),
        "min_amount": float(loan_type.min_amount),
        "tenure_options": loan_type.tenure_options,
        "required_fields": loan_type.required_fields,
        "created_at": loan_type.created_at.isoformat(),
    }


def _serialize_loan(loan):
    return {
        "id": loan.id,
        "user_id": loan.user_id,
        "loan_type_id": loan.loan_type_id,
        "loan_type": loan.loan_type.name if loan.loan_type else None,
        "principal_amount": float(loan.principal_amount),
        "interest_rate": float(loan.interest_rate),
        "tenure_months": loan.term_months,
        "user_inputs": loan.user_inputs,
        "eligibility_status": loan.eligibility_status,
        "status": loan.status,
        "risk_score": loan.risk_score,
        "decision_notes": loan.decision_notes,
        "monthly_payment": float(loan.monthly_payment),
        "total_payment": float(loan.total_payment),
        "total_interest": float(loan.total_interest),
        "total_paid": float(loan.total_paid),
        "next_due_date": loan.next_due_date.isoformat() if loan.next_due_date else None,
        "created_at": loan.created_at.isoformat(),
    }


def _serialize_emi_schedule(schedule_item):
    return {
        "installment_number": schedule_item.installment_number,
        "due_date": schedule_item.due_date.isoformat(),
        "opening_balance": float(schedule_item.opening_balance),
        "emi_amount": float(schedule_item.emi_amount),
        "principal_component": float(schedule_item.principal_component),
        "interest_component": float(schedule_item.interest_component),
        "closing_balance": float(schedule_item.closing_balance),
        "is_paid": schedule_item.is_paid,
    }


def _occurrence_step(frequency):
    if frequency == Transaction.RECUR_DAILY:
        return timedelta(days=1)
    if frequency == Transaction.RECUR_WEEKLY:
        return timedelta(days=7)
    if frequency == Transaction.RECUR_MONTHLY:
        return None
    if frequency == Transaction.RECUR_YEARLY:
        return "yearly"
    return None


def _advance_transaction_date(current_date, frequency):
    if frequency == Transaction.RECUR_MONTHLY:
        year = current_date.year + (1 if current_date.month == 12 else 0)
        month = 1 if current_date.month == 12 else current_date.month + 1
        day = min(current_date.day, monthrange(year, month)[1])
        return current_date.replace(year=year, month=month, day=day)
    if frequency == Transaction.RECUR_YEARLY:
        year = current_date.year + 1
        day = min(current_date.day, monthrange(year, current_date.month)[1])
        return current_date.replace(year=year, day=day)
    step = _occurrence_step(frequency)
    if step:
        return current_date + step
    return current_date


def _forecast_recurring_transactions(user, start_date, end_date):
    events = []
    recurring_transactions = Transaction.objects.filter(
        user=user,
        is_recurring=True,
    ).exclude(recurring_frequency=Transaction.RECUR_NONE).select_related("account", "category")
    for tx_obj in recurring_transactions:
        event_date = tx_obj.date
        while event_date < start_date:
            next_date = _advance_transaction_date(event_date, tx_obj.recurring_frequency)
            if next_date == event_date:
                break
            event_date = next_date
        while event_date <= end_date:
            delta = tx_obj.amount if tx_obj.type == Transaction.TYPE_INCOME else -tx_obj.amount
            events.append(
                {
                    "date": event_date,
                    "title": tx_obj.description,
                    "kind": "income" if tx_obj.type == Transaction.TYPE_INCOME else "expense",
                    "amount": tx_obj.amount,
                    "delta": delta,
                    "account_name": tx_obj.account.name if tx_obj.account else "-",
                    "detail": f"Recurring {tx_obj.get_type_display().lower()}",
                }
            )
            next_date = _advance_transaction_date(event_date, tx_obj.recurring_frequency)
            if next_date == event_date:
                break
            event_date = next_date
    return events


def _build_cashflow_timeline(user, days=45):
    today = timezone.localdate()
    end_date = today + timedelta(days=days)
    events = []

    for event in _forecast_recurring_transactions(user, today, end_date):
        events.append(event)

    for loan in Loan.objects.filter(user=user, status=Loan.STATUS_ACTIVE, next_due_date__isnull=False):
        due_date = loan.next_due_date
        while due_date and due_date <= end_date:
            if due_date >= today:
                events.append(
                    {
                        "date": due_date,
                        "title": loan.name,
                        "kind": "loan",
                        "amount": loan.monthly_payment,
                        "delta": -loan.monthly_payment,
                        "account_name": "Loan schedule",
                        "detail": "Planned EMI / monthly loan payment",
                    }
                )
            due_date = _advance_date(due_date, SavingsJar.FREQ_MONTHLY)

    for jar in SavingsJar.objects.filter(user=user, auto_transfer_amount__gt=0).select_related("source_account"):
        next_date = jar.next_auto_transfer_on
        while next_date and next_date <= end_date:
            if next_date >= today:
                events.append(
                    {
                        "date": next_date,
                        "title": jar.name,
                        "kind": "savings",
                        "amount": jar.auto_transfer_amount,
                        "delta": -jar.auto_transfer_amount,
                        "account_name": jar.source_account.name if jar.source_account else "-",
                        "detail": "Scheduled savings auto-transfer",
                    }
                )
            next_date = _advance_date(next_date, jar.auto_transfer_frequency)

    pending_requests = PaymentRequest.objects.filter(payer=user, status=PaymentRequest.STATUS_PENDING).select_related("requester")
    for request_obj in pending_requests:
        events.append(
            {
                "date": request_obj.created_at.date(),
                "title": f"Request from {_display_name(request_obj.requester)}",
                "kind": "transfer",
                "amount": request_obj.amount,
                "delta": -request_obj.amount,
                "account_name": request_obj.recipient_account.name,
                "detail": "Pending user-to-user money request",
            }
        )

    events.sort(key=lambda item: (item["date"], item["delta"]))
    running_net = Decimal("0.00")
    chart_labels = []
    chart_values = []
    grouped = defaultdict(list)
    for event in events:
        grouped[event["date"]].append(event)
        running_net += event["delta"]
        chart_labels.append(event["date"].strftime("%b %d"))
        chart_values.append(float(running_net))

    timeline_rows = []
    running_net = Decimal("0.00")
    for day in sorted(grouped.keys()):
        for event in grouped[day]:
            running_net += event["delta"]
            timeline_rows.append({**event, "running_net": running_net})

    return {
        "rows": timeline_rows[:18],
        "chart": {"labels": chart_labels[:18], "values": chart_values[:18]},
        "upcoming_outflow": sum((-row["delta"] for row in timeline_rows if row["delta"] < 0), Decimal("0.00")),
        "upcoming_inflow": sum((row["delta"] for row in timeline_rows if row["delta"] > 0), Decimal("0.00")),
    }


def _build_ai_financial_coach(user):
    today = timezone.localdate()
    month_start = today.replace(day=1)
    previous_month_end = month_start - timedelta(days=1)
    previous_month_start = previous_month_end.replace(day=1)
    transactions = Transaction.objects.filter(user=user)

    current_food = (
        transactions.filter(
            type=Transaction.TYPE_EXPENSE,
            date__gte=month_start,
            category__name__icontains="food",
        ).aggregate(total=Sum("amount"))["total"]
        or Decimal("0")
    )
    previous_food = (
        transactions.filter(
            type=Transaction.TYPE_EXPENSE,
            date__gte=previous_month_start,
            date__lte=previous_month_end,
            category__name__icontains="food",
        ).aggregate(total=Sum("amount"))["total"]
        or Decimal("0")
    )
    total_balance = Account.objects.filter(user=user).aggregate(total=Sum("balance"))["total"] or Decimal("0")
    jar_gap = None
    top_gap_jar = (
        SavingsJar.objects.filter(user=user, target_amount__gt=0)
        .order_by("target_amount")
        .first()
    )
    if top_gap_jar:
        jar_gap = max(top_gap_jar.target_amount - top_gap_jar.balance, Decimal("0.00"))
    active_loan = Loan.objects.filter(user=user, status=Loan.STATUS_ACTIVE).order_by("next_due_date", "created_at").first()
    upcoming = _build_cashflow_timeline(user, days=30)

    coach_cards = []
    if previous_food > 0:
        change = ((current_food - previous_food) / previous_food) * 100
        direction = "above" if change >= 0 else "below"
        coach_cards.append(
            {
                "title": "Food spending trend",
                "tone": "warning" if change > 10 else "positive",
                "summary": f"Food spend is {abs(change):.0f}% {direction} last month.",
                "action": "Set a dining cap for the next 7 days or move a small buffer into groceries.",
            }
        )
    if top_gap_jar and jar_gap and jar_gap > 0:
        suggested = min(Decimal("40.00"), jar_gap, max(total_balance * Decimal("0.05"), Decimal("10.00")))
        coach_cards.append(
            {
                "title": f"Goal boost for {top_gap_jar.name}",
                "tone": "positive",
                "summary": f"Moving {_currency(suggested)} now would push this jar closer to its target.",
                "action": f"Top up {top_gap_jar.name} this week to reduce the remaining gap of {_currency(jar_gap)}.",
            }
        )
    if active_loan:
        coach_cards.append(
            {
                "title": "Loan focus",
                "tone": "info",
                "summary": f"{active_loan.name} has {_currency(active_loan.remaining_balance)} remaining and the next due date is {active_loan.next_due_date:%b %d, %Y}.",
                "action": "Pay a little above the monthly amount when you have surplus cash to reduce interest drag.",
            }
        )
    if upcoming["upcoming_outflow"] > upcoming["upcoming_inflow"]:
        shortfall = upcoming["upcoming_outflow"] - upcoming["upcoming_inflow"]
        coach_cards.append(
            {
                "title": "30-day cashflow watch",
                "tone": "warning",
                "summary": f"Scheduled outflows exceed planned inflows by {_currency(shortfall)} over the next 30 days.",
                "action": "Delay optional spending or move money into the account that handles your next loan or savings rule.",
            }
        )
    if not coach_cards:
        coach_cards.append(
            {
                "title": "Stable momentum",
                "tone": "positive",
                "summary": "Your recent spending, savings rules, and loan schedule look balanced.",
                "action": "Keep recurring items accurate so the timeline stays reliable.",
            }
        )
    return coach_cards[:4]


def _build_user_payment_qr_payload(account):
    profile = getattr(account.user, "profile", None)
    display_name = _display_name(account.user)
    token = signing.dumps({"account_id": account.id}, salt="finova-user-payment-qr")
    payload = {"token": token, "user": display_name, "account": account.name}
    if profile and profile.transfer_handle:
        payload["handle"] = profile.transfer_handle
    if profile and profile.share_avatar_in_qr and _avatar_url(account.user):
        payload["avatar"] = _avatar_url(account.user)
    return f"finova://pay?{urlencode(payload)}"


def _seed_defaults(user):
    if not Account.objects.filter(user=user).exists():
        Account.objects.create(user=user, name="Primary Bank", type=Account.TYPE_BANK, balance=Decimal("0"))
    if not Category.objects.filter(user=user).exists():
        defaults = [
            ("Food", "fa-utensils", "bg-rose-500"),
            ("Transport", "fa-car", "bg-sky-500"),
            ("Bills", "fa-file-invoice-dollar", "bg-indigo-500"),
            ("Shopping", "fa-bag-shopping", "bg-violet-500"),
            ("Salary", "fa-wallet", "bg-emerald-500"),
        ]
        for name, icon, color in defaults:
            Category.objects.create(user=user, name=name, icon=icon, color=color)


def auth_gateway(request):
    _ensure_bank_users()
    if request.user.is_authenticated:
        return redirect("dashboard")
    return render(request, "finance/auth_gateway.html")


def register_view(request):
    _ensure_bank_users()
    if request.user.is_authenticated:
        return redirect("dashboard")
    if request.method == "POST":
        form = UserCreationForm(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, "Account created successfully. Please log in.")
            return redirect("login")
        messages.error(request, "Unable to create account. Please check the form.")
    else:
        form = UserCreationForm()
    return render(request, "registration/register.html", {"form": form})


@login_required
def app_logout_view(request):
    logout(request)
    messages.success(request, "You have been logged out successfully.")
    return redirect("auth_gateway")


@login_required
def dashboard_view(request):
    _ensure_bank_users()
    if _is_bank_user(request.user):
        return render(request, "finance/bank_dashboard.html", _build_bank_dashboard_context(request.user))
    _seed_defaults(request.user)
    _apply_recurring_rules(request.user)
    _mark_budget_alerts(request.user)
    _mark_goal_alerts(request.user)
    _mark_loan_alerts(request.user)
    today = timezone.localdate()
    user_transactions = Transaction.objects.filter(user=request.user)
    income = user_transactions.filter(type=Transaction.TYPE_INCOME).aggregate(total=Sum("amount"))["total"] or Decimal("0")
    expense = user_transactions.filter(type=Transaction.TYPE_EXPENSE).aggregate(total=Sum("amount"))["total"] or Decimal("0")
    total_balance = Account.objects.filter(user=request.user).aggregate(total=Sum("balance"))["total"] or Decimal("0")
    savings = income - expense

    monthly_budget = Budget.objects.filter(user=request.user, month=today.month, year=today.year)
    total_budget_amount = monthly_budget.aggregate(total=Sum("amount"))["total"] or Decimal("0")
    total_budget_spent = sum((budget.spent_amount for budget in monthly_budget), Decimal("0"))
    budget_progress = 0
    if total_budget_amount > 0:
        budget_progress = min(100, round((total_budget_spent / total_budget_amount) * 100, 2))

    top_category = (
        user_transactions.filter(type=Transaction.TYPE_EXPENSE, category__isnull=False)
        .values("category__name")
        .annotate(total=Sum("amount"))
        .order_by("-total")
        .first()
    )
    highest_category = top_category["category__name"] if top_category else "N/A"

    month_start = today.replace(day=1)
    days_elapsed = max(1, (today - month_start).days + 1)
    monthly_expense_total = (
        user_transactions.filter(type=Transaction.TYPE_EXPENSE, date__gte=month_start).aggregate(total=Sum("amount"))["total"]
        or Decimal("0")
    )
    average_daily_expense = monthly_expense_total / Decimal(days_elapsed)

    pie_rows = (
        user_transactions.filter(type=Transaction.TYPE_EXPENSE, category__isnull=False)
        .values("category__name")
        .annotate(total=Sum("amount"))
        .order_by("-total")[:8]
    )
    pie_labels = [row["category__name"] for row in pie_rows]
    pie_data = [float(row["total"]) for row in pie_rows]

    monthly_labels = []
    monthly_expense_data = []
    monthly_income_data = []
    for start in _month_window(6):
        end = (start + timedelta(days=32)).replace(day=1)
        monthly_labels.append(start.strftime("%b %Y"))
        exp_total = (
            user_transactions.filter(type=Transaction.TYPE_EXPENSE, date__gte=start, date__lt=end)
            .aggregate(total=Sum("amount"))["total"]
            or Decimal("0")
        )
        inc_total = (
            user_transactions.filter(type=Transaction.TYPE_INCOME, date__gte=start, date__lt=end)
            .aggregate(total=Sum("amount"))["total"]
            or Decimal("0")
        )
        monthly_expense_data.append(float(exp_total))
        monthly_income_data.append(float(inc_total))

    week_labels = []
    week_data = []
    for index in range(6, -1, -1):
        day = today - timedelta(days=index)
        total_day = (
            user_transactions.filter(type=Transaction.TYPE_EXPENSE, date=day).aggregate(total=Sum("amount"))["total"]
            or Decimal("0")
        )
        week_labels.append(day.strftime("%a"))
        week_data.append(float(total_day))

    previous_month_start = (month_start - timedelta(days=1)).replace(day=1)
    previous_month_end = month_start
    previous_month_expense = (
        user_transactions.filter(
            type=Transaction.TYPE_EXPENSE,
            date__gte=previous_month_start,
            date__lt=previous_month_end,
        ).aggregate(total=Sum("amount"))["total"]
        or Decimal("0")
    )

    expense_delta = Decimal("0")
    if previous_month_expense > 0:
        expense_delta = ((monthly_expense_total - previous_month_expense) / previous_month_expense) * 100

    insights = [
        f"Highest spending category: {highest_category}.",
        f"Monthly spend change: {expense_delta:+.2f}% compared with last month.",
        f"Savings trend: {_currency(savings)} net saved so far.",
    ]
    cashflow_timeline = _build_cashflow_timeline(request.user, days=45)
    coach_cards = _build_ai_financial_coach(request.user)
    active_loan_count = Loan.objects.filter(user=request.user, status=Loan.STATUS_ACTIVE).count()

    context = {
        "active_page": "dashboard",
        "total_balance": total_balance,
        "total_income": income,
        "total_expense": expense,
        "total_savings": savings,
        "monthly_budget_progress": budget_progress,
        "monthly_budget_amount": total_budget_amount,
        "monthly_budget_spent": total_budget_spent,
        "highest_expense_category": highest_category,
        "avg_daily_expense": average_daily_expense,
        "insights": insights,
        "coach_cards": coach_cards,
        "cashflow_timeline": cashflow_timeline["rows"],
        "cashflow_summary": {
            "inflow": cashflow_timeline["upcoming_inflow"],
            "outflow": cashflow_timeline["upcoming_outflow"],
            "net": cashflow_timeline["upcoming_inflow"] - cashflow_timeline["upcoming_outflow"],
            "active_loans": active_loan_count,
        },
        "expense_chart": {"labels": pie_labels, "data": pie_data},
        "monthly_expense_chart": {"labels": monthly_labels, "data": monthly_expense_data},
        "income_expense_chart": {
            "labels": monthly_labels,
            "income": monthly_income_data,
            "expense": monthly_expense_data,
        },
        "weekly_spending_chart": {"labels": week_labels, "data": week_data},
        "cashflow_timeline_chart": cashflow_timeline["chart"],
        "scan_shortcut_url": f"{reverse_lazy('transactions')}#scan-pay",
        "scan_autostart_url": f"{reverse_lazy('transactions')}?autostart_scan=1#scan-pay",
    }
    return render(request, "finance/dashboard.html", context)


def _transactions_page_context(request, *, form=None, qr_payment_form=None, payment_request_form=None):
    _seed_defaults(request.user)
    _apply_recurring_rules(request.user)
    qs = Transaction.objects.filter(user=request.user).select_related("category", "account")
    user_accounts = Account.objects.filter(user=request.user)
    q = request.GET.get("q", "").strip()
    type_filter = request.GET.get("type", "")
    account_filter = request.GET.get("account", "")
    category_filter = request.GET.get("category", "")
    receive_account_filter = request.GET.get("receive_account", "")
    sort = request.GET.get("sort", "-date")

    if q:
        qs = qs.filter(Q(description__icontains=q) | Q(category__name__icontains=q))
    if type_filter in {Transaction.TYPE_INCOME, Transaction.TYPE_EXPENSE}:
        qs = qs.filter(type=type_filter)
    if account_filter.isdigit():
        qs = qs.filter(account_id=int(account_filter))
    if category_filter.isdigit():
        qs = qs.filter(category_id=int(category_filter))

    sort_map = {
        "date": "date",
        "-date": "-date",
        "amount": "amount",
        "-amount": "-amount",
        "type": "type",
        "-type": "-type",
        "category": "category__name",
        "-category": "-category__name",
    }
    qs = qs.order_by(sort_map.get(sort, "-date"), "-created_at")

    paginator = Paginator(qs, 10)
    page_obj = paginator.get_page(request.GET.get("page"))
    form = form or TransactionForm(user=request.user)
    qr_payment_form = qr_payment_form or QRPaymentForm(user=request.user, prefix="qrpay")
    payment_request_form = payment_request_form or PaymentRequestForm(user=request.user, prefix="request")
    incoming_payment_requests = list(
        PaymentRequest.objects.filter(payer=request.user, status=PaymentRequest.STATUS_PENDING)
        .select_related("requester", "recipient_account")[:6]
    )
    for payment_request in incoming_payment_requests:
        payment_request.approval_form = PaymentRequestApprovalForm(
            user=request.user,
            request_amount=payment_request.amount,
            prefix=f"approve-{payment_request.id}",
        )
    receive_qr_account = user_accounts.filter(pk=receive_account_filter).first() if receive_account_filter.isdigit() else None
    if receive_qr_account is None:
        receive_qr_account = user_accounts.first()
    favorite_beneficiaries = Beneficiary.objects.filter(user=request.user).select_related("account", "account__user")[:6]
    beneficiary_accounts = Account.objects.exclude(user=request.user).select_related("user").order_by("user__username", "name")[:20]
    outgoing_requests = PaymentRequest.objects.filter(requester=request.user).select_related("payer", "recipient_account")[:6]
    budget_map = {}
    today = timezone.localdate()
    for budget in Budget.objects.filter(user=request.user, month=today.month, year=today.year).select_related("category"):
        budget_map[str(budget.category_id)] = {
            "category": budget.category.name,
            "amount": float(budget.amount),
            "spent": float(budget.spent_amount),
            "remaining": float(max(budget.amount - budget.spent_amount, Decimal("0.00"))),
        }
    return {
        "active_page": "transactions",
        "form": form,
        "qr_payment_form": qr_payment_form,
        "payment_request_form": payment_request_form,
        "incoming_payment_requests": incoming_payment_requests,
        "outgoing_payment_requests": outgoing_requests,
        "favorite_beneficiaries": favorite_beneficiaries,
        "beneficiary_accounts": beneficiary_accounts,
        "page_obj": page_obj,
        "accounts": user_accounts,
        "categories": Category.objects.filter(user=request.user),
        "receive_qr_account": receive_qr_account,
        "receive_qr_accounts": user_accounts,
        "user_qr_payload": _build_user_payment_qr_payload(receive_qr_account) if receive_qr_account else "",
        "receive_qr_avatar_url": _avatar_url(request.user),
        "receive_qr_display_name": _display_name(request.user),
        "q": q,
        "type_filter": type_filter,
        "account_filter": account_filter,
        "category_filter": category_filter,
        "receive_account_filter": receive_account_filter,
        "sort": sort,
        "budget_guardrails": budget_map,
        "autostart_scan": request.GET.get("autostart_scan") == "1",
    }


@login_required
def transactions_view(request):
    return render(request, "finance/transactions.html", _transactions_page_context(request))


@login_required
def qr_payment_create(request):
    if request.method != "POST":
        return redirect("transactions")

    form = QRPaymentForm(request.POST, user=request.user, prefix="qrpay")
    if not form.is_valid():
        messages.error(request, "QR payment failed. Check scanned data and form fields.")
        return redirect("transactions")

    from_account = form.cleaned_data["from_account"]
    recipient_account = form.cleaned_data["recipient_account_obj"]
    recipient_user = recipient_account.user
    amount = form.cleaned_data["amount"]
    note = form.cleaned_data.get("note") or "QR payment"
    sender_name = request.user.get_full_name().strip() or request.user.username
    recipient_name = recipient_user.get_full_name().strip() or recipient_user.username

    with db_transaction.atomic():
        from_account.balance -= amount
        recipient_account.balance += amount
        from_account.save(update_fields=["balance"])
        recipient_account.save(update_fields=["balance"])

        sender_category, _ = Category.objects.get_or_create(
            user=request.user,
            name="QR Transfers",
            defaults={"icon": "fa-qrcode", "color": "bg-cyan-600"},
        )
        recipient_category, _ = Category.objects.get_or_create(
            user=recipient_user,
            name="QR Transfers",
            defaults={"icon": "fa-qrcode", "color": "bg-cyan-600"},
        )

        Transaction.objects.create(
            user=request.user,
            amount=amount,
            type=Transaction.TYPE_EXPENSE,
            category=sender_category,
            account=from_account,
            description=f"QR transfer to {recipient_name} ({recipient_account.name}) - {note}",
            date=timezone.localdate(),
        )
        Transaction.objects.create(
            user=recipient_user,
            amount=amount,
            type=Transaction.TYPE_INCOME,
            category=recipient_category,
            account=recipient_account,
            description=f"QR transfer from {sender_name} ({from_account.name}) - {note}",
            date=timezone.localdate(),
        )

    _touch_beneficiary(request.user, recipient_account)
    _notify(
        recipient_user,
        "Money received",
        f"{sender_name} sent you {_currency(amount)} to {recipient_account.name}.",
        Notification.TYPE_SUCCESS,
    )
    messages.success(request, f"Transferred {_currency(amount)} to {recipient_name} successfully.")
    return redirect("transactions")


@login_required
def payment_request_create(request):
    if request.method != "POST":
        return redirect("transactions")

    form = PaymentRequestForm(request.POST, user=request.user, prefix="request")
    if not form.is_valid():
        messages.error(request, "Unable to create payment request.")
        return redirect("transactions")

    payment_request = PaymentRequest.objects.create(
        requester=request.user,
        payer=form.cleaned_data["payer"],
        recipient_account=form.cleaned_data["recipient_account"],
        amount=form.cleaned_data["amount"],
        note=form.cleaned_data.get("note") or "",
    )
    _notify(
        payment_request.payer,
        "Payment requested",
        f"{_display_name(request.user)} requested {_currency(payment_request.amount)} from you.",
        Notification.TYPE_INFO,
    )
    messages.success(request, "Payment request created successfully.")
    return redirect("transactions")


@login_required
def payment_request_decide(request, pk, decision):
    payment_request = get_object_or_404(PaymentRequest, pk=pk, payer=request.user)
    if request.method != "POST" or payment_request.status != PaymentRequest.STATUS_PENDING:
        return redirect("transactions")

    if decision == "decline":
        payment_request.status = PaymentRequest.STATUS_DECLINED
        payment_request.save(update_fields=["status", "updated_at"])
        _notify(
            payment_request.requester,
            "Payment request declined",
            f"{_display_name(request.user)} declined your request for {_currency(payment_request.amount)}.",
            Notification.TYPE_WARNING,
        )
        messages.info(request, "Payment request declined.")
        return redirect("transactions")

    form = PaymentRequestApprovalForm(
        request.POST,
        user=request.user,
        request_amount=payment_request.amount,
        prefix=f"approve-{payment_request.id}",
    )
    if not form.is_valid():
        messages.error(request, "Unable to approve payment request.")
        return redirect("transactions")

    from_account = form.cleaned_data["from_account"]
    recipient_account = payment_request.recipient_account
    with db_transaction.atomic():
        from_account.balance -= payment_request.amount
        recipient_account.balance += payment_request.amount
        from_account.save(update_fields=["balance"])
        recipient_account.save(update_fields=["balance"])
        sender_category, _ = Category.objects.get_or_create(
            user=request.user,
            name="Request Payments",
            defaults={"icon": "fa-hand-holding-dollar", "color": "bg-sky-600"},
        )
        receiver_category, _ = Category.objects.get_or_create(
            user=payment_request.requester,
            name="Request Payments",
            defaults={"icon": "fa-hand-holding-dollar", "color": "bg-sky-600"},
        )
        Transaction.objects.create(
            user=request.user,
            amount=payment_request.amount,
            type=Transaction.TYPE_EXPENSE,
            category=sender_category,
            account=from_account,
            description=f"Approved request for {_display_name(payment_request.requester)} - {payment_request.note or 'Payment request'}",
            date=timezone.localdate(),
        )
        Transaction.objects.create(
            user=payment_request.requester,
            amount=payment_request.amount,
            type=Transaction.TYPE_INCOME,
            category=receiver_category,
            account=recipient_account,
            description=f"Payment received from {_display_name(request.user)} - {payment_request.note or 'Payment request'}",
            date=timezone.localdate(),
        )
        payment_request.status = PaymentRequest.STATUS_APPROVED
        payment_request.approved_from_account = from_account
        payment_request.save(update_fields=["status", "approved_from_account", "updated_at"])

    _touch_beneficiary(request.user, recipient_account)
    _notify(
        payment_request.requester,
        "Payment request approved",
        f"{_display_name(request.user)} approved your request for {_currency(payment_request.amount)}.",
        Notification.TYPE_SUCCESS,
    )
    messages.success(request, "Payment request approved and transferred.")
    return redirect("transactions")


@login_required
def beneficiary_create(request):
    if request.method != "POST":
        return redirect("transactions")

    form = BeneficiaryForm(request.POST, user=request.user)
    if not form.is_valid():
        messages.error(request, "Unable to save beneficiary.")
        return redirect("transactions")

    beneficiary, created = Beneficiary.objects.get_or_create(
        user=request.user,
        account=form.cleaned_data["account"],
        defaults={
            "nickname": form.cleaned_data.get("nickname") or "",
            "is_favorite": form.cleaned_data.get("is_favorite", True),
        },
    )
    if not created:
        beneficiary.nickname = form.cleaned_data.get("nickname") or beneficiary.nickname
        beneficiary.is_favorite = form.cleaned_data.get("is_favorite", beneficiary.is_favorite)
        beneficiary.save(update_fields=["nickname", "is_favorite"])
    messages.success(request, "Beneficiary saved.")
    return redirect("transactions")


@login_required
def transaction_create(request):
    if request.method != "POST":
        return redirect("transactions")

    form = TransactionForm(request.POST, user=request.user)
    if not form.is_valid():
        messages.error(request, "Unable to add transaction. Check the form fields.")
        return render(request, "finance/transactions.html", _transactions_page_context(request, form=form))

    tx_obj = form.save(commit=False)
    tx_obj.user = request.user
    tx_obj.category = _resolve_transaction_category(form, request.user)
    budget_state = None
    if tx_obj.type == Transaction.TYPE_EXPENSE:
        budget_state = _budget_status(request.user, tx_obj.category, tx_obj.amount, tx_obj.date)
    if budget_state and not form.cleaned_data.get("confirm_over_budget"):
        form.add_error(
            None,
            f"Budget limit crossed for {tx_obj.category.name}. You will exceed the budget by {_currency(budget_state['over_by'])}. Confirm to continue or cancel payment.",
        )
        return render(request, "finance/transactions.html", _transactions_page_context(request, form=form))
    tx_obj.save()
    _apply_transaction_to_account(tx_obj)
    messages.success(request, "Transaction added successfully.")
    return redirect("transactions")


@login_required
def transaction_edit(request, pk):
    tx_obj = get_object_or_404(Transaction, pk=pk, user=request.user)
    if request.method == "POST":
        _apply_transaction_to_account(tx_obj, reverse=True)
        form = TransactionForm(request.POST, instance=tx_obj, user=request.user)
        if form.is_valid():
            tx_obj = form.save()
            tx_obj.category = _resolve_transaction_category(form, request.user)
            tx_obj.save(update_fields=["category"])
            _apply_transaction_to_account(tx_obj)
            messages.success(request, "Transaction updated.")
            return redirect("transactions")
        _apply_transaction_to_account(tx_obj)
        messages.error(request, "Unable to update transaction.")
        return redirect("transactions")

    form = TransactionForm(instance=tx_obj, user=request.user)
    return render(
        request,
        "finance/transaction_form.html",
        {"active_page": "transactions", "form": form, "transaction": tx_obj, "mode": "edit"},
    )


@login_required
def transaction_delete(request, pk):
    tx_obj = get_object_or_404(Transaction, pk=pk, user=request.user)
    if request.method == "POST":
        _apply_transaction_to_account(tx_obj, reverse=True)
        tx_obj.delete()
        messages.success(request, "Transaction deleted.")
    return redirect("transactions")


@login_required
def accounts_view(request):
    _seed_defaults(request.user)
    if request.method == "POST":
        form = AccountForm(request.POST)
        if form.is_valid():
            account = form.save(commit=False)
            account.user = request.user
            account.set_pin(form.cleaned_data["pin"])
            account.save()
            messages.success(request, "Account added.")
            return redirect("accounts")
        messages.error(request, "Unable to add account.")
    else:
        form = AccountForm()

    transfer_form = TransferForm(user=request.user)
    accounts = list(Account.objects.filter(user=request.user))
    unlocked_account_ids = _get_unlocked_account_ids(request)
    for account in accounts:
        account.bank_logo_url = _bank_logo_url(account.bank_name)
        account.is_balance_unlocked = (account.id in unlocked_account_ids) or (not account.pin_hash)
    return render(
        request,
        "finance/accounts.html",
        {
            "active_page": "accounts",
            "form": form,
            "transfer_form": transfer_form,
            "accounts": accounts,
            "indian_bank_options": INDIAN_BANK_OPTIONS,
        },
    )


@login_required
def account_check_balance(request, pk):
    if request.method != "POST":
        return redirect("accounts")

    account = get_object_or_404(Account, pk=pk, user=request.user)
    pin = (request.POST.get("account_pin") or "").strip()
    if not pin:
        messages.error(request, f"Enter PIN to view balance for {account.name}.")
        return redirect("accounts")
    if not account.check_pin(pin):
        messages.error(request, f"Invalid PIN for {account.name}.")
        return redirect("accounts")

    unlocked = _get_unlocked_account_ids(request)
    unlocked.add(account.id)
    request.session["unlocked_account_ids"] = list(unlocked)
    messages.success(request, f"Balance unlocked for {account.name}.")
    return redirect("accounts")


@login_required
def account_detail_view(request, pk):
    account = get_object_or_404(Account, pk=pk, user=request.user)
    account.bank_logo_url = _bank_logo_url(account.bank_name)
    show_details = not account.pin_hash
    pin_form = AccountPinForm(prefix="verify")
    reset_pin_form = AccountPinResetForm(prefix="reset")
    forgot_pin_form = AccountPinForgotForm(prefix="forgot")
    delete_form = AccountDeleteForm(prefix="delete")

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "verify_pin":
            pin_form = AccountPinForm(request.POST, prefix="verify")
            if pin_form.is_valid() and account.check_pin(pin_form.cleaned_data["account_pin"]):
                show_details = True
                messages.success(request, "Account PIN verified.")
            else:
                messages.error(request, "Invalid account PIN.")
        elif action == "reset_pin":
            reset_pin_form = AccountPinResetForm(request.POST, prefix="reset")
            if reset_pin_form.is_valid():
                current_pin = reset_pin_form.cleaned_data["current_pin"]
                if not account.check_pin(current_pin):
                    reset_pin_form.add_error("current_pin", "Current PIN is incorrect.")
                    messages.error(request, "Unable to reset PIN.")
                else:
                    account.set_pin(reset_pin_form.cleaned_data["new_pin"])
                    account.save(update_fields=["pin_hash"])
                    show_details = True
                    messages.success(request, "Account PIN reset successfully.")
            else:
                messages.error(request, "Unable to reset PIN.")
        elif action == "forgot_pin":
            forgot_pin_form = AccountPinForgotForm(request.POST, prefix="forgot")
            if forgot_pin_form.is_valid():
                login_password = forgot_pin_form.cleaned_data["login_password"]
                if not request.user.check_password(login_password):
                    forgot_pin_form.add_error("login_password", "Login password is incorrect.")
                    messages.error(request, "Unable to update PIN via forgot PIN.")
                else:
                    account.set_pin(forgot_pin_form.cleaned_data["new_pin"])
                    account.save(update_fields=["pin_hash"])
                    show_details = True
                    messages.success(request, "Account PIN updated via forgot PIN.")
            else:
                messages.error(request, "Unable to update PIN via forgot PIN.")
        elif action == "delete_account":
            delete_form = AccountDeleteForm(request.POST, prefix="delete")
            if delete_form.is_valid():
                confirm_name = (delete_form.cleaned_data["confirm_name"] or "").strip()
                account_pin = (delete_form.cleaned_data["account_pin"] or "").strip()
                if confirm_name != account.name:
                    delete_form.add_error("confirm_name", "Account name does not match.")
                    messages.error(request, "Unable to delete account.")
                elif account.pin_hash and not account.check_pin(account_pin):
                    delete_form.add_error("account_pin", "Invalid account PIN.")
                    messages.error(request, "Unable to delete account.")
                else:
                    account_name = account.name
                    unlocked = _get_unlocked_account_ids(request)
                    if account.id in unlocked:
                        unlocked.remove(account.id)
                        request.session["unlocked_account_ids"] = list(unlocked)
                    account.delete()
                    messages.success(request, f"Account '{account_name}' deleted successfully.")
                    return redirect("accounts")
            else:
                messages.error(request, "Unable to delete account.")

    account_transactions = (
        Transaction.objects.filter(user=request.user, account=account)
        .select_related("category")
        .order_by("-date", "-created_at")[:15]
    )

    return render(
        request,
        "finance/account_detail.html",
        {
            "active_page": "accounts",
            "account": account,
            "pin_form": pin_form,
            "reset_pin_form": reset_pin_form,
            "forgot_pin_form": forgot_pin_form,
            "delete_form": delete_form,
            "show_details": show_details,
            "account_transactions": account_transactions,
        },
    )


@login_required
def transfer_between_accounts(request):
    if request.method != "POST":
        return redirect("accounts")

    form = TransferForm(request.POST, user=request.user)
    if not form.is_valid():
        messages.error(request, "Transfer failed. Check details.")
        return redirect("accounts")

    from_account = form.cleaned_data["from_account"]
    to_account = form.cleaned_data["to_account"]
    amount = form.cleaned_data["amount"]
    description = form.cleaned_data["description"] or "Internal transfer"

    with db_transaction.atomic():
        from_account.balance -= amount
        to_account.balance += amount
        from_account.save(update_fields=["balance"])
        to_account.save(update_fields=["balance"])

        transfer_category, _ = Category.objects.get_or_create(
            user=request.user,
            name="Transfers",
            defaults={"icon": "fa-right-left", "color": "bg-slate-500"},
        )

        Transaction.objects.create(
            user=request.user,
            amount=amount,
            type=Transaction.TYPE_EXPENSE,
            category=transfer_category,
            account=from_account,
            description=f"{description} to {to_account.name}",
            date=timezone.localdate(),
        )
        Transaction.objects.create(
            user=request.user,
            amount=amount,
            type=Transaction.TYPE_INCOME,
            category=transfer_category,
            account=to_account,
            description=f"{description} from {from_account.name}",
            date=timezone.localdate(),
        )

    messages.success(request, "Transfer completed.")
    return redirect("accounts")


@login_required
def my_cards_view(request):
    if request.method == "POST":
        card_form = CardAccountForm(request.POST)
        if card_form.is_valid():
            card_account = card_form.save(commit=False)
            card_account.user = request.user
            card_account.type = Account.TYPE_CARD
            card_account.set_pin(card_form.cleaned_data["pin"])
            card_account.save()
            messages.success(request, "Card added successfully.")
            return redirect("my_cards")
        messages.error(request, "Unable to add card. Check required details.")
    else:
        card_form = CardAccountForm()

    card_accounts = Account.objects.filter(user=request.user, type=Account.TYPE_CARD)
    card_transactions = (
        Transaction.objects.filter(user=request.user, account__in=card_accounts)
        .select_related("account", "category")
        .order_by("-date", "-created_at")
    )
    selected_card = request.GET.get("card", "").strip()
    if selected_card.isdigit():
        card_transactions = card_transactions.filter(account_id=int(selected_card))

    cards = []
    for account in card_accounts:
        account_transactions = card_transactions.filter(account=account)
        total_expense = (
            account_transactions.filter(type=Transaction.TYPE_EXPENSE).aggregate(total=Sum("amount"))["total"] or Decimal("0")
        )
        total_income = (
            account_transactions.filter(type=Transaction.TYPE_INCOME).aggregate(total=Sum("amount"))["total"] or Decimal("0")
        )
        cards.append(
            {
                "account": account,
                "tx_count": account_transactions.count(),
                "expense": total_expense,
                "income": total_income,
                "net": total_income - total_expense,
                "bank_logo_url": _bank_logo_url(account.bank_name),
            }
        )

    return render(
        request,
        "finance/my_cards.html",
        {
            "active_page": "my_cards",
            "cards": cards,
            "recent_transactions": card_transactions[:20],
            "card_form": card_form,
            "card_accounts": card_accounts,
            "selected_card": selected_card,
            "indian_bank_options": INDIAN_BANK_OPTIONS,
        },
    )


@login_required
def categories_view(request):
    if request.method == "POST":
        form = CategoryForm(request.POST)
        if form.is_valid():
            category = form.save(commit=False)
            category.user = request.user
            category.save()
            messages.success(request, "Category created.")
            return redirect("categories")
        messages.error(request, "Unable to create category.")
    else:
        form = CategoryForm()
    categories = Category.objects.filter(user=request.user)
    return render(
        request,
        "finance/categories.html",
        {"active_page": "categories", "form": form, "categories": categories},
    )


@login_required
def category_edit(request, pk):
    category = get_object_or_404(Category, pk=pk, user=request.user)
    if request.method != "POST":
        return redirect("categories")

    form = CategoryForm(request.POST, instance=category)
    if form.is_valid():
        form.save()
        messages.success(request, "Category updated.")
    else:
        messages.error(request, "Unable to update category.")
    return redirect("categories")


@login_required
def budgets_view(request):
    budget_form = BudgetForm(user=request.user)
    goal_form = GoalForm()
    contribution_form = GoalContributionForm()

    if request.method == "POST":
        action = request.POST.get("action", "save_budget")
        if action == "save_goal":
            goal_form = GoalForm(request.POST)
            if goal_form.is_valid():
                goal = goal_form.save(commit=False)
                goal.user = request.user
                goal.save()
                messages.success(request, "Goal created.")
            else:
                messages.error(request, "Unable to create goal.")
        else:
            budget_form = BudgetForm(request.POST, user=request.user)
            if budget_form.is_valid():
                category_value = budget_form.cleaned_data["category"]
                amount = budget_form.cleaned_data["amount"]
                month = budget_form.cleaned_data["month"]
                year = budget_form.cleaned_data["year"]

                if category_value == BudgetForm.ALL_CATEGORIES:
                    categories = Category.objects.filter(user=request.user)
                    updated = 0
                    for category in categories:
                        Budget.objects.update_or_create(
                            user=request.user,
                            category=category,
                            month=month,
                            year=year,
                            defaults={"amount": amount},
                        )
                        updated += 1
                    messages.success(request, f"Budget saved for {updated} categories.")
                else:
                    category = get_object_or_404(Category, pk=int(category_value), user=request.user)
                    Budget.objects.update_or_create(
                        user=request.user,
                        category=category,
                        month=month,
                        year=year,
                        defaults={"amount": amount},
                    )
                    messages.success(request, "Budget saved.")
            else:
                messages.error(request, "Unable to save budget.")

        if budget_form.is_valid() or goal_form.is_valid():
            return redirect("budgets")

    budgets = Budget.objects.filter(user=request.user)
    goals = Goal.objects.filter(user=request.user)
    return render(
        request,
        "finance/planning.html",
        {
            "active_page": "budgets",
            "budget_form": budget_form,
            "goal_form": goal_form,
            "contribution_form": contribution_form,
            "budgets": budgets,
            "goals": goals,
        },
    )


@login_required
def goals_view(request):
    return redirect("budgets")


@login_required
def goal_contribute(request, pk):
    goal = get_object_or_404(Goal, pk=pk, user=request.user)
    if request.method != "POST":
        return redirect("budgets")

    form = GoalContributionForm(request.POST)
    if form.is_valid():
        goal.saved_amount += form.cleaned_data["amount"]
        goal.save(update_fields=["saved_amount"])
        messages.success(request, "Goal contribution added.")
    else:
        messages.error(request, "Invalid contribution amount.")
    return redirect("budgets")


@login_required
def savings_jar_view(request):
    _apply_recurring_rules(request.user)
    if not SavingsJar.objects.filter(user=request.user).exists():
        SavingsJar.objects.create(user=request.user, name="Emergency Fund")
    jar_form = SavingsJarForm(user=request.user, prefix="jar")
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "create_jar":
            jar_form = SavingsJarForm(request.POST, user=request.user, prefix="jar")
            deposit_form = SavingsJarDepositForm(user=request.user)
            withdraw_form = SavingsJarWithdrawForm(user=request.user)
            if jar_form.is_valid():
                jar = jar_form.save(commit=False)
                jar.user = request.user
                jar.save()
                messages.success(request, f"{jar.name} created successfully.")
                return redirect("savings_jar")
            messages.error(request, "Unable to create savings jar.")
        elif action == "withdraw":
            withdraw_form = SavingsJarWithdrawForm(request.POST, user=request.user)
            deposit_form = SavingsJarDepositForm(user=request.user)
            if withdraw_form.is_valid():
                jar = withdraw_form.cleaned_data["jar"]
                destination_account = withdraw_form.cleaned_data["destination_account"]
                amount = withdraw_form.cleaned_data["amount"]
                note = withdraw_form.cleaned_data["note"]
                if jar.balance < amount:
                    messages.error(request, "Insufficient Savings Jar balance.")
                    return redirect("savings_jar")

                with db_transaction.atomic():
                    jar.balance -= amount
                    jar.save(update_fields=["balance", "updated_at"])
                    destination_account.balance += amount
                    destination_account.save(update_fields=["balance"])
                    SavingsJarEntry.objects.create(
                        jar=jar,
                        amount=amount,
                        entry_type=SavingsJarEntry.TYPE_WITHDRAW,
                        account=destination_account,
                        note=note,
                    )
                messages.success(request, "Savings withdrawn to selected account.")
                _notify(
                    request.user,
                    "Savings withdrawn",
                    f"{_currency(amount)} moved from {jar.name} to {destination_account.name}.",
                    Notification.TYPE_INFO,
                )
                return redirect("savings_jar")
            messages.error(request, "Unable to withdraw amount.")
        else:
            deposit_form = SavingsJarDepositForm(request.POST, user=request.user)
            withdraw_form = SavingsJarWithdrawForm(user=request.user)
            if deposit_form.is_valid():
                jar = deposit_form.cleaned_data["jar"]
                source_account = deposit_form.cleaned_data["source_account"]
                amount = deposit_form.cleaned_data["amount"]
                note = deposit_form.cleaned_data["note"]
                with db_transaction.atomic():
                    source_account.balance -= amount
                    source_account.save(update_fields=["balance"])
                    jar.balance += amount
                    jar.save(update_fields=["balance", "updated_at"])
                    SavingsJarEntry.objects.create(
                        jar=jar,
                        amount=amount,
                        entry_type=SavingsJarEntry.TYPE_DEPOSIT,
                        account=source_account,
                        note=note,
                    )
                messages.success(request, "Amount added to Savings Jar.")
                _notify(
                    request.user,
                    "Savings updated",
                    f"{_currency(amount)} added to {jar.name}.",
                    Notification.TYPE_SUCCESS,
                )
                return redirect("savings_jar")
            messages.error(request, "Unable to add amount.")
    else:
        deposit_form = SavingsJarDepositForm(user=request.user)
        withdraw_form = SavingsJarWithdrawForm(user=request.user)

    jars = SavingsJar.objects.filter(user=request.user).select_related("source_account")
    return render(
        request,
        "finance/savings_jar.html",
        {
            "active_page": "savings_jar",
            "jars": jars,
            "jar_form": jar_form,
            "deposit_form": deposit_form,
            "withdraw_form": withdraw_form,
            "entries": SavingsJarEntry.objects.filter(jar__user=request.user).select_related("jar", "account")[:20],
        },
    )


@login_required
def reports_view(request):
    _apply_recurring_rules(request.user)
    month_filter = request.GET.get("month", "").strip()
    month_search = request.GET.get("search_month", "").strip().lower()

    tx_qs = Transaction.objects.filter(user=request.user)
    parsed_month = _parse_month_key(month_filter) if month_filter else None
    if parsed_month:
        tx_qs = tx_qs.filter(date__year=parsed_month[0], date__month=parsed_month[1])

    monthly = (
        tx_qs.annotate(month=TruncMonth("date"))
        .values("month")
        .annotate(
            income=Sum(
                Case(
                    When(type=Transaction.TYPE_INCOME, then="amount"),
                    default=Value(0),
                    output_field=DecimalField(max_digits=12, decimal_places=2),
                )
            ),
            expense=Sum(
                Case(
                    When(type=Transaction.TYPE_EXPENSE, then="amount"),
                    default=Value(0),
                    output_field=DecimalField(max_digits=12, decimal_places=2),
                )
            ),
            tx_count=Count("id"),
        )
        .order_by("-month")
    )

    report_rows = []
    for row in monthly:
        month_label = row["month"].strftime("%b %Y")
        if month_search and month_search not in month_label.lower() and month_search not in row["month"].strftime("%Y-%m"):
            continue
        income = row["income"] or Decimal("0")
        expense = row["expense"] or Decimal("0")
        report_rows.append(
            {
                "month": month_label,
                "month_key": row["month"].strftime("%Y-%m"),
                "income": income,
                "expense": expense,
                "net": income - expense,
                "tx_count": row["tx_count"],
            }
        )

    available_months = (
        Transaction.objects.filter(user=request.user)
        .annotate(month=TruncMonth("date"))
        .values_list("month", flat=True)
        .distinct()
        .order_by("-month")
    )

    category_breakdown = (
        tx_qs.filter(type=Transaction.TYPE_EXPENSE, category__isnull=False)
        .values("category__name")
        .annotate(total=Sum("amount"))
        .order_by("-total")[:8]
    )

    chart_rows = list(reversed(report_rows))
    chart_data = {
        "labels": [row["month"] for row in chart_rows],
        "income": [float(row["income"]) for row in chart_rows],
        "expense": [float(row["expense"]) for row in chart_rows],
        "net": [float(row["net"]) for row in chart_rows],
    }

    detailed_transactions = (
        tx_qs.select_related("category", "account")
        .order_by("-date", "-created_at")[:100]
    )

    return render(
        request,
        "finance/reports.html",
        {
            "active_page": "reports",
            "report_rows": report_rows,
            "month_filter": month_filter,
            "month_search": request.GET.get("search_month", "").strip(),
            "available_months": available_months,
            "chart_data": chart_data,
            "category_breakdown": category_breakdown,
            "detailed_transactions": detailed_transactions,
        },
    )


@login_required
def export_transactions_csv(request):
    rows = Transaction.objects.filter(user=request.user).select_related("category", "account")
    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = 'attachment; filename="transactions.csv"'
    writer = csv.writer(response)
    writer.writerow(["Date", "Type", "Category", "Account", "Description", "Amount"])
    for tx_obj in rows:
        writer.writerow(
            [
                tx_obj.date.isoformat(),
                tx_obj.get_type_display(),
                tx_obj.category.name if tx_obj.category else "-",
                tx_obj.account.name if tx_obj.account else "-",
                tx_obj.description,
                str(tx_obj.amount),
            ]
        )
    return response


@login_required
def export_reports_csv(request):
    month_filter = request.GET.get("month", "").strip()
    month_search = request.GET.get("search_month", "").strip().lower()

    tx_qs = Transaction.objects.filter(user=request.user)
    parsed_month = _parse_month_key(month_filter) if month_filter else None
    if parsed_month:
        tx_qs = tx_qs.filter(date__year=parsed_month[0], date__month=parsed_month[1])

    monthly = (
        tx_qs.annotate(month=TruncMonth("date"))
        .values("month")
        .annotate(
            income=Sum(
                Case(
                    When(type=Transaction.TYPE_INCOME, then="amount"),
                    default=Value(0),
                    output_field=DecimalField(max_digits=12, decimal_places=2),
                )
            ),
            expense=Sum(
                Case(
                    When(type=Transaction.TYPE_EXPENSE, then="amount"),
                    default=Value(0),
                    output_field=DecimalField(max_digits=12, decimal_places=2),
                )
            ),
            tx_count=Count("id"),
        )
        .order_by("month")
    )
    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = 'attachment; filename="reports.csv"'
    writer = csv.writer(response)
    writer.writerow(["Month", "Income", "Expense", "Net", "Transactions"])
    for row in monthly:
        month_key = row["month"].strftime("%Y-%m")
        month_label = row["month"].strftime("%b %Y")
        if month_search and month_search not in month_label.lower() and month_search not in month_key:
            continue
        income = row["income"] or Decimal("0")
        expense = row["expense"] or Decimal("0")
        writer.writerow([month_key, str(income), str(expense), str(income - expense), row["tx_count"]])

    writer.writerow([])
    writer.writerow(["Detailed Transactions"])
    writer.writerow(["Date", "Type", "Category", "Account", "Description", "Amount"])
    for tx_obj in tx_qs.select_related("category", "account").order_by("-date", "-created_at"):
        writer.writerow(
            [
                tx_obj.date.isoformat(),
                tx_obj.get_type_display(),
                tx_obj.category.name if tx_obj.category else "-",
                tx_obj.account.name if tx_obj.account else "-",
                tx_obj.description,
                str(tx_obj.amount),
            ]
        )
    return response


@login_required
def notifications_view(request):
    _apply_recurring_rules(request.user)
    notifications = Notification.objects.filter(user=request.user)
    if request.method == "POST":
        notifications.filter(is_read=False).update(is_read=True)
        messages.success(request, "Notifications marked as read.")
        return redirect("notifications")
    return render(
        request,
        "finance/notifications.html",
        {
            "active_page": "notifications",
            "notifications": notifications[:50],
        },
    )


@login_required
def autopays_view(request):
    _apply_recurring_rules(request.user)
    loans = (
        Loan.objects.filter(user=request.user)
        .select_related("disbursement_account", "loan_type")
        .order_by("-auto_pay_enabled", "next_due_date", "-created_at")
    )

    if request.method == "POST":
        action = request.POST.get("action")
        loan = get_object_or_404(Loan, pk=request.POST.get("loan_id"), user=request.user)

        if action == "resume_autopay":
            if not loan.disbursement_account:
                messages.error(request, "Select an auto-debit account before resuming autopay.")
            else:
                loan.auto_pay_enabled = True
                loan.save(update_fields=["auto_pay_enabled"])
                messages.success(request, f"Autopay resumed for {loan.name}.")
            return redirect("autopays")

        if action == "pause_autopay":
            loan.auto_pay_enabled = False
            loan.save(update_fields=["auto_pay_enabled"])
            messages.success(request, f"Autopay paused for {loan.name}.")
            return redirect("autopays")

        if action == "stop_autopay":
            loan.auto_pay_enabled = False
            loan.save(update_fields=["auto_pay_enabled"])
            messages.success(request, f"Autopay stopped for {loan.name}.")
            return redirect("autopays")

        if action == "edit_autopay":
            form = LoanAutopayForm(request.POST, user=request.user)
            if form.is_valid():
                loan.disbursement_account = form.cleaned_data["source_account"]
                loan.auto_pay_enabled = form.cleaned_data["enable_auto_pay"]
                loan.save(update_fields=["disbursement_account", "auto_pay_enabled"])
                messages.success(request, f"Autopay settings updated for {loan.name}.")
                return redirect("autopays")
            messages.error(request, "Unable to update autopay settings.")
        else:
            messages.error(request, "Unknown autopay action.")

    autopay_rows = []
    for loan in loans:
        autopay_rows.append(
            {
                "loan": loan,
                "status_label": "Running" if loan.auto_pay_enabled else "Paused",
                "status_tone": "emerald" if loan.auto_pay_enabled else "amber",
                "form": LoanAutopayForm(
                    user=request.user,
                    initial={
                        "loan_id": loan.id,
                        "source_account": loan.disbursement_account_id,
                        "enable_auto_pay": loan.auto_pay_enabled,
                    },
                ),
            }
        )

    recent_autopay_notifications = Notification.objects.filter(
        user=request.user,
        title__in=["Loan autopay successful", "Loan autopay failed", "Loan autopay skipped"],
    )[:12]

    return render(
        request,
        "finance/autopays.html",
        {
            "active_page": "autopays",
            "autopay_rows": autopay_rows,
            "recent_autopay_notifications": recent_autopay_notifications,
        },
    )


@login_required
def bank_loans_view(request):
    _ensure_bank_users()
    if not _is_bank_user(request.user):
        return redirect("loans")

    bank_name = _bank_name_for_user(request.user)
    if request.method == "POST":
        action = request.POST.get("action")
        loan = get_object_or_404(
            Loan.objects.select_related("user", "loan_type", "disbursement_account"),
            pk=request.POST.get("loan_id"),
        )
        if _loan_requested_bank_name(loan) != bank_name:
            messages.error(request, "This loan request is not assigned to your bank.")
            return redirect("bank_loans")

        if action == "approve_loan":
            if loan.status != Loan.STATUS_PENDING:
                messages.error(request, "Only pending loan requests can be approved.")
                return redirect("bank_loans")
            try:
                approve_loan(loan)
            except ValueError as exc:
                messages.error(request, str(exc))
                return redirect("bank_loans")
            if loan.disbursement_account:
                loan.disbursement_account.balance += loan.amount
                loan.disbursement_account.save(update_fields=["balance"])
            _notify(
                loan.user,
                "Loan approved",
                f"{loan.loan_type.name if loan.loan_type else loan.name} was approved by {bank_name}.",
                Notification.TYPE_SUCCESS,
            )
            messages.success(request, f"{loan.name} approved successfully.")
            return redirect("bank_loans")

        if action == "reject_loan":
            if loan.status != Loan.STATUS_PENDING:
                messages.error(request, "Only pending loan requests can be rejected.")
                return redirect("bank_loans")
            reason = (request.POST.get("reason") or "").strip() or f"Rejected by {bank_name} review team."
            reject_loan(loan, reason)
            _notify(
                loan.user,
                "Loan rejected",
                f"{loan.loan_type.name if loan.loan_type else loan.name} was rejected by {bank_name}.",
                Notification.TYPE_WARNING,
            )
            messages.success(request, f"{loan.name} rejected.")
            return redirect("bank_loans")

        messages.error(request, "Unknown bank loan action.")
        return redirect("bank_loans")

    loan_rows = _bank_loan_rows(bank_name)
    pending_rows = [row for row in loan_rows if row["loan"].status == Loan.STATUS_PENDING]
    decided_rows = [row for row in loan_rows if row["loan"].status != Loan.STATUS_PENDING]

    return render(
        request,
        "finance/bank_loans.html",
        {
            "active_page": "loans",
            "bank_workspace": True,
            "bank_name": bank_name,
            "loan_rows": loan_rows,
            "pending_rows": pending_rows,
            "decided_rows": decided_rows[:12],
        },
    )


@login_required
def bank_users_view(request):
    _ensure_bank_users()
    if not _is_bank_user(request.user):
        return redirect("dashboard")

    customers = list(
        _bank_customer_queryset().prefetch_related("accounts", "loans", "transactions")
    )
    selected_user = None
    selected_user_id = request.GET.get("user")
    if selected_user_id and str(selected_user_id).isdigit():
        selected_user = next((customer for customer in customers if customer.id == int(selected_user_id)), None)
    if not selected_user and customers:
        selected_user = customers[0]

    selected_account = None
    if selected_user:
        selected_account_id = request.GET.get("account")
        selected_accounts = list(Account.objects.filter(user=selected_user).order_by("name"))
        if selected_account_id and str(selected_account_id).isdigit():
            selected_account = next((account for account in selected_accounts if account.id == int(selected_account_id)), None)
        if not selected_account and selected_accounts:
            selected_account = selected_accounts[0]
    else:
        selected_accounts = []

    if request.method == "POST" and selected_user:
        action = request.POST.get("action")
        profile, _ = Profile.objects.get_or_create(user=selected_user)
        if action == "update_customer_profile":
            user_form = UserForm(request.POST, instance=selected_user)
            profile_form = ProfileForm(request.POST, request.FILES, instance=profile)
            if user_form.is_valid() and profile_form.is_valid():
                user_form.save()
                profile_form.save()
                messages.success(request, f"{selected_user.username} updated successfully.")
                return redirect(f"{reverse_lazy('bank_users')}?user={selected_user.id}")
            messages.error(request, "Unable to update customer profile.")
        elif action == "update_customer_account" and selected_account:
            account_form = BankAccountEditForm(request.POST, instance=selected_account)
            if account_form.is_valid():
                account_form.save()
                messages.success(request, f"{selected_account.name} updated successfully.")
                return redirect(f"{reverse_lazy('bank_users')}?user={selected_user.id}&account={selected_account.id}")
            messages.error(request, "Unable to update customer account.")
        elif action == "delete_customer":
            confirm_username = (request.POST.get("confirm_username") or "").strip()
            if confirm_username != selected_user.username:
                messages.error(request, "Enter the exact username to delete this customer.")
            else:
                deleted_username = selected_user.username
                selected_user.delete()
                messages.success(request, f"{deleted_username} and related records were deleted successfully.")
                return redirect("bank_users")
        else:
            messages.error(request, "Unknown customer management action.")

    if selected_user:
        selected_profile, _ = Profile.objects.get_or_create(user=selected_user)
        user_form = UserForm(instance=selected_user)
        profile_form = ProfileForm(instance=selected_profile)
        account_form = BankAccountEditForm(instance=selected_account) if selected_account else None
        recent_transactions = (
            Transaction.objects.filter(user=selected_user).select_related("account", "category").order_by("-date", "-created_at")[:12]
        )
        customer_loans = Loan.objects.filter(user=selected_user).select_related("loan_type").order_by("-created_at")
    else:
        selected_profile = None
        user_form = None
        profile_form = None
        account_form = None
        recent_transactions = []
        customer_loans = []

    customer_rows = []
    for customer in customers:
        customer_accounts = list(customer.accounts.all())
        customer_loans_all = list(customer.loans.all())
        customer_rows.append(
            {
                "user": customer,
                "account_count": len(customer_accounts),
                "loan_count": len(customer_loans_all),
                "total_balance": sum((account.balance for account in customer_accounts), Decimal("0.00")),
                "recent_activity": customer.transactions.order_by("-date", "-created_at").first(),
                "loans_preview": customer_loans_all[:3],
            }
        )

    return render(
        request,
        "finance/bank_users.html",
        {
            "active_page": "customers",
            "bank_workspace": True,
            "bank_name": _bank_name_for_user(request.user),
            "customer_rows": customer_rows,
            "selected_user": selected_user,
            "selected_profile": selected_profile,
            "selected_accounts": selected_accounts,
            "selected_account": selected_account,
            "user_form": user_form,
            "profile_form": profile_form,
            "account_form": account_form,
            "recent_transactions": recent_transactions,
            "customer_loans": customer_loans,
        },
    )


def _loan_summary(amount, annual_rate, term_months):
    monthly_rate = (annual_rate / Decimal("100")) / Decimal("12")
    if monthly_rate == 0:
        payment = amount / term_months
    else:
        factor = (Decimal("1") + monthly_rate) ** term_months
        payment = amount * monthly_rate * factor / (factor - Decimal("1"))
    payment = payment.quantize(Decimal("0.01"))
    total_payment = (payment * term_months).quantize(Decimal("0.01"))
    total_interest = (total_payment - amount).quantize(Decimal("0.01"))
    balance = amount
    amortization = []
    for month in range(1, term_months + 1):
        interest = (balance * monthly_rate).quantize(Decimal("0.01")) if monthly_rate else Decimal("0.00")
        principal = (payment - interest).quantize(Decimal("0.01"))
        if month == term_months:
            principal = balance
            payment = (principal + interest).quantize(Decimal("0.01"))
        balance = (balance - principal).quantize(Decimal("0.01"))
        amortization.append(
            {
                "month": month,
                "payment": payment,
                "interest": interest,
                "principal": principal,
                "balance": max(balance, Decimal("0.00")),
            }
        )
    return {
        "payment": payment,
        "interest": total_interest,
        "amount": amount,
        "total": total_payment,
        "payment_fmt": _currency(payment),
        "interest_fmt": _currency(total_interest),
        "amount_fmt": _currency(amount),
        "total_fmt": _currency(total_payment),
        "amortization": amortization,
    }


def _loan_detail(loan):
    summary = _loan_summary(loan.amount, loan.annual_rate, loan.term_months)
    paid_months = int((loan.total_paid / loan.monthly_payment).quantize(Decimal("1"))) if loan.monthly_payment > 0 else 0
    paid_months = max(0, min(paid_months, len(summary["amortization"])))
    remaining_schedule = summary["amortization"][paid_months:paid_months + 4]
    next_interest = remaining_schedule[0]["interest"] if remaining_schedule else Decimal("0.00")
    principal_left = loan.remaining_balance
    payoff_eta = None
    if loan.monthly_payment > 0 and loan.status == Loan.STATUS_ACTIVE:
        months_left = int((principal_left / loan.monthly_payment).to_integral_value(rounding=ROUND_UP)) if principal_left > 0 else 0
        payoff_eta = timezone.localdate() + timedelta(days=max(months_left, 1) * 30) if months_left else timezone.localdate()
    return {
        "loan": loan,
        "remaining_schedule": remaining_schedule,
        "next_interest": next_interest,
        "months_paid": paid_months,
        "months_left": max(loan.term_months - paid_months, 0),
        "payoff_eta": payoff_eta,
        "utilization_percent": 0 if loan.total_payment <= 0 else round((loan.total_paid / loan.total_payment) * 100, 2),
    }


@login_required
def loans_view(request):
    if _is_bank_user(request.user):
        return bank_loans_view(request)
    seed_default_loan_types()
    _apply_recurring_rules(request.user)
    today = timezone.localdate()
    loan_form = LoanRequestForm(user=request.user, initial={"start_date": today})
    payment_form = LoanPaymentForm()
    result = None
    amortization = []
    amount = Decimal("100000.00")
    term_months = 24

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "pay_loan":
            payment_form = LoanPaymentForm(request.POST)
            if payment_form.is_valid():
                loan = get_object_or_404(Loan, pk=payment_form.cleaned_data["loan_id"], user=request.user)
                amount_paid = payment_form.cleaned_data["amount"]
                loan.total_paid = min(loan.total_payment, loan.total_paid + amount_paid)
                if loan.total_paid >= loan.total_payment:
                    loan.status = Loan.STATUS_PAID
                    loan.next_due_date = None
                elif loan.next_due_date:
                    loan.next_due_date = _advance_date(loan.next_due_date, SavingsJar.FREQ_MONTHLY)
                loan.save(update_fields=["total_paid", "status", "next_due_date"])
                _notify(
                    request.user,
                    "Loan payment recorded",
                    f"Recorded {_currency(amount_paid)} toward {loan.name}.",
                    Notification.TYPE_SUCCESS,
                )
                messages.success(request, "Loan payment recorded.")
                return redirect("loans")
        else:
            loan_form = LoanRequestForm(
                request.POST,
                user=request.user,
                require_disbursement_details=(action == "request_loan"),
            )
            if loan_form.is_valid():
                loan_type = loan_form.cleaned_data["loan_type"]
                amount = loan_form.cleaned_data["amount"]
                term_months = loan_form.cleaned_data["term_months"]
                user_inputs = {}
                raw_inputs = loan_form.cleaned_data.get("user_inputs_json") or "{}"
                try:
                    user_inputs = json.loads(raw_inputs)
                except json.JSONDecodeError:
                    loan_form.add_error(None, "Dynamic loan details are invalid. Please fill the form again.")
                    user_inputs = None
                if user_inputs is not None:
                    try:
                        result = _loan_summary(amount, loan_type.interest_rate, term_months)
                        amortization = result["amortization"][:24]
                        result["interest_rate"] = loan_type.interest_rate
                        if action == "request_loan":
                            loan = create_loan_application(
                                user=request.user,
                                loan_type=loan_type,
                                principal_amount=amount,
                                tenure_months=term_months,
                                user_inputs=user_inputs,
                            )
                            loan.start_date = loan_form.cleaned_data["start_date"]
                            loan.disbursement_account = loan_form.cleaned_data.get("disbursement_account")
                            loan.disbursement_bank_name = loan_form.cleaned_data.get("disbursement_bank_name") or ""
                            loan.disbursement_account_number = loan_form.cleaned_data.get("disbursement_account_number") or ""
                            loan.disbursement_ifsc_code = loan_form.cleaned_data.get("disbursement_ifsc_code") or ""
                            loan.auto_pay_enabled = loan_form.cleaned_data.get("enable_auto_pay", False)
                            loan.save(
                                update_fields=[
                                    "start_date",
                                    "disbursement_account",
                                    "disbursement_bank_name",
                                    "disbursement_account_number",
                                    "disbursement_ifsc_code",
                                    "auto_pay_enabled",
                                ]
                            )
                            requested_bank_name = _loan_requested_bank_name(loan)
                            bank_user = _bank_user_for_name(requested_bank_name)
                            _notify(
                                request.user,
                                "Loan application submitted",
                                f"Your {loan_type.name} loan application was submitted to {requested_bank_name or 'the bank'} for review.",
                                Notification.TYPE_INFO,
                            )
                            if bank_user:
                                _notify(
                                    bank_user,
                                    "New loan application",
                                    f"{request.user.username} submitted a {loan_type.name} loan request for review.",
                                    Notification.TYPE_INFO,
                                )
                            messages.success(request, f"{loan_type.name} loan application submitted for bank review.")
                            return redirect("loans")
                    except ValueError as exc:
                        details = exc.args[0]
                        if isinstance(details, dict):
                            for field_name, error_message in details.items():
                                if field_name in loan_form.fields:
                                    loan_form.add_error(field_name, error_message)
                                else:
                                    loan_form.add_error(None, f"{field_name}: {error_message}")
                        else:
                            loan_form.add_error(None, str(details))
            else:
                result = None

    recent_loans = Loan.objects.filter(user=request.user).order_by("-created_at")
    active_loans = list(recent_loans.filter(status=Loan.STATUS_ACTIVE)[:6])
    loan_details = [_loan_detail(loan) for loan in active_loans]
    loan_portfolio = {
        "active_count": len(active_loans),
        "total_borrowed": sum((loan.amount for loan in active_loans), Decimal("0.00")),
        "remaining_balance": sum((loan.remaining_balance for loan in active_loans), Decimal("0.00")),
        "next_due_total": sum((loan.monthly_payment for loan in active_loans if loan.next_due_date), Decimal("0.00")),
    }
    return render(
        request,
        "finance/loans.html",
        {
            "active_page": "loans",
            "loan_form": loan_form,
            "payment_form": payment_form,
            "result": result,
            "amortization": amortization,
            "recent_loans": recent_loans[:8],
            "active_loans": active_loans,
            "loan_details": loan_details,
            "loan_portfolio": loan_portfolio,
            "loan_types_json": [_serialize_loan_type(item) for item in LoanType.objects.all()],
            "amount": amount,
            "term_months": term_months,
        },
    )


@login_required
def loan_types_api(request, pk=None):
    seed_default_loan_types()
    if pk is not None:
        loan_type = get_object_or_404(LoanType, pk=pk)
        return JsonResponse(_serialize_loan_type(loan_type))
    rows = [_serialize_loan_type(item) for item in LoanType.objects.all()]
    return JsonResponse({"results": rows})


@login_required
def loans_apply_api(request):
    if request.method != "POST":
        return JsonResponse({"error": "POST required."}, status=405)
    payload = _parse_request_payload(request)
    loan_type = get_object_or_404(LoanType, pk=payload.get("loan_type_id"))
    amount = payload.get("amount") or payload.get("principal_amount")
    tenure_months = payload.get("tenure_months")
    user_inputs = payload.get("user_inputs") or {}
    if isinstance(user_inputs, str):
        try:
            user_inputs = json.loads(user_inputs)
        except json.JSONDecodeError:
            return JsonResponse({"errors": {"user_inputs": "Invalid JSON payload."}}, status=400)
    try:
        loan = create_loan_application(
            user=request.user,
            loan_type=loan_type,
            principal_amount=amount,
            tenure_months=tenure_months,
            user_inputs=user_inputs,
        )
    except ValueError as exc:
        return JsonResponse({"errors": exc.args[0]}, status=400)
    return JsonResponse(_serialize_loan(loan), status=201)


@login_required
def loan_detail_api(request, pk):
    loan = get_object_or_404(Loan.objects.select_related("loan_type"), pk=pk)
    if loan.user_id != request.user.id:
        return JsonResponse({"error": "Forbidden."}, status=403)
    return JsonResponse(_serialize_loan(loan))


@login_required
def user_loans_api(request, user_id):
    if request.user.id != user_id:
        return JsonResponse({"error": "Forbidden."}, status=403)
    rows = [_serialize_loan(item) for item in Loan.objects.filter(user_id=user_id).select_related("loan_type")]
    return JsonResponse({"results": rows})


@login_required
def loan_check_eligibility_api(request, pk):
    if request.method != "POST":
        return JsonResponse({"error": "POST required."}, status=405)
    loan = get_object_or_404(Loan.objects.select_related("loan_type"), pk=pk)
    if loan.user_id != request.user.id:
        return JsonResponse({"error": "Forbidden."}, status=403)
    evaluate_eligibility(loan, loan.loan_type, loan.user_inputs)
    loan.save(update_fields=["risk_score", "eligibility_status", "decision_notes"])
    return JsonResponse(_serialize_loan(loan))


@login_required
def loan_approve_api(request, pk):
    if request.method != "PUT":
        return JsonResponse({"error": "PUT required."}, status=405)
    loan = get_object_or_404(Loan.objects.select_related("loan_type"), pk=pk)
    if request.user.is_staff or loan.user_id == request.user.id:
        try:
            approved = approve_loan(loan)
        except ValueError as exc:
            return JsonResponse({"error": str(exc)}, status=400)
        return JsonResponse(_serialize_loan(approved))
    return JsonResponse({"error": "Forbidden."}, status=403)


@login_required
def loan_reject_api(request, pk):
    if request.method != "PUT":
        return JsonResponse({"error": "PUT required."}, status=405)
    loan = get_object_or_404(Loan, pk=pk)
    if not (request.user.is_staff or loan.user_id == request.user.id):
        return JsonResponse({"error": "Forbidden."}, status=403)
    payload = _parse_request_payload(request)
    rejected = reject_loan(loan, payload.get("reason") or "Rejected by system rules.")
    return JsonResponse(_serialize_loan(rejected))


@login_required
def loan_schedule_api(request, pk):
    loan = get_object_or_404(Loan, pk=pk)
    if loan.user_id != request.user.id and not request.user.is_staff:
        return JsonResponse({"error": "Forbidden."}, status=403)
    schedule = [_serialize_emi_schedule(item) for item in loan.emi_schedule.all()]
    return JsonResponse({"loan_id": loan.id, "schedule": schedule})


@login_required
def loan_payment_api(request):
    if request.method != "POST":
        return JsonResponse({"error": "POST required."}, status=405)
    payload = _parse_request_payload(request)
    loan = get_object_or_404(Loan, pk=payload.get("loan_id"))
    if loan.user_id != request.user.id:
        return JsonResponse({"error": "Forbidden."}, status=403)
    try:
        payment = record_loan_payment(loan, payload.get("amount"))
    except ValueError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    return JsonResponse(
        {
            "payment_id": payment.id,
            "loan": _serialize_loan(loan),
            "amount": float(payment.amount),
            "paid_on": payment.paid_on.isoformat(),
        },
        status=201,
    )


@login_required
def profile_view(request):
    profile = _profile_instance_for_user(request.user)
    if request.method == "POST":
        user_form = UserForm(request.POST, instance=request.user)
        profile_form = ProfileForm(request.POST, request.FILES, instance=profile)
        if user_form.is_valid() and profile_form.is_valid():
            user_form.save()
            profile_form.save()
            _notify(request.user, "Profile updated", "Your profile and QR identity settings were updated.", Notification.TYPE_SUCCESS)
            messages.success(request, "Profile updated.")
            return redirect("profile")
        messages.error(request, "Unable to update profile.")
    else:
        user_form = UserForm(instance=request.user)
        profile_form = ProfileForm(instance=profile)

    if _is_bank_user(request.user):
        return render(
            request,
            "finance/bank_profile.html",
            _build_bank_profile_context(request.user, profile, user_form, profile_form),
        )

    return render(
        request,
        "finance/profile.html",
        {
            "active_page": "profile",
            "user_form": user_form,
            "profile_form": profile_form,
            "profile": profile,
            "recent_notifications": Notification.objects.filter(user=request.user)[:5],
            "saved_beneficiaries": Beneficiary.objects.filter(user=request.user).select_related("account", "account__user")[:6],
            "profile_qr_account": Account.objects.filter(user=request.user).first(),
            "profile_qr_payload": _build_user_payment_qr_payload(Account.objects.filter(user=request.user).first())
            if Account.objects.filter(user=request.user).exists()
            else "",
        },
    )


@login_required
def settings_view(request):
    return render(request, "finance/settings.html", {"active_page": "settings"})


class FintechPasswordChangeView(PasswordChangeView):
    template_name = "finance/password_change.html"
    success_url = reverse_lazy("profile")
