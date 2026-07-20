from decimal import Decimal

from django import template
from django.contrib.auth import get_user_model
from django.db.models import Count, Sum
from django.utils import timezone

from finance.models import Account, Loan, PaymentRequest, Transaction

register = template.Library()


@register.inclusion_tag("admin/includes/dashboard_metrics.html")
def finova_dashboard_metrics():
    today = timezone.localdate()
    month_transactions = Transaction.objects.filter(date__year=today.year, date__month=today.month)
    income_total = month_transactions.filter(type=Transaction.TYPE_INCOME).aggregate(total=Sum("amount"))["total"] or Decimal("0.00")
    expense_total = month_transactions.filter(type=Transaction.TYPE_EXPENSE).aggregate(total=Sum("amount"))["total"] or Decimal("0.00")

    metrics = [
        {
            "label": "Users",
            "value": get_user_model().objects.count(),
            "helper": "Registered platform accounts",
            "tone": "primary",
        },
        {
            "label": "Transactions",
            "value": Transaction.objects.count(),
            "helper": "All recorded ledger entries",
            "tone": "teal",
        },
        {
            "label": "Monthly Inflow",
            "value": income_total,
            "helper": f"{today.strftime('%B %Y')} income volume",
            "tone": "success",
            "currency": True,
        },
        {
            "label": "Monthly Outflow",
            "value": expense_total,
            "helper": f"{today.strftime('%B %Y')} expense volume",
            "tone": "warning",
            "currency": True,
        },
    ]
    return {"metrics": metrics}


@register.inclusion_tag("admin/includes/recent_transactions.html")
def finova_recent_transactions(limit=6):
    transactions = Transaction.objects.select_related("user", "category", "account")[:limit]
    return {"transactions": transactions}


@register.inclusion_tag("admin/includes/loan_pipeline.html")
def finova_loan_pipeline():
    pipeline = (
        Loan.objects.values("status")
        .annotate(total=Count("id"))
        .order_by("status")
    )
    labels = {
        Loan.STATUS_PENDING: "Pending review",
        Loan.STATUS_APPROVED: "Approved",
        Loan.STATUS_ACTIVE: "Active",
        Loan.STATUS_PAID: "Paid",
        Loan.STATUS_REJECTED: "Rejected",
        Loan.STATUS_CLOSED: "Closed",
    }
    items = [{"label": labels.get(row["status"], row["status"].title()), "total": row["total"]} for row in pipeline]
    return {"items": items}


@register.inclusion_tag("admin/includes/ops_snapshot.html")
def finova_ops_snapshot():
    pending_requests = PaymentRequest.objects.filter(status=PaymentRequest.STATUS_PENDING).count()
    snapshot = [
        {"label": "Pending payment requests", "value": pending_requests},
        {"label": "Linked accounts", "value": Account.objects.count()},
        {"label": "Loans awaiting action", "value": Loan.objects.filter(status=Loan.STATUS_PENDING).count()},
        {"label": "Active loans", "value": Loan.objects.filter(status=Loan.STATUS_ACTIVE).count()},
    ]
    return {"snapshot": snapshot}
