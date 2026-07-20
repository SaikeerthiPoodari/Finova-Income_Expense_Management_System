from calendar import monthrange
from datetime import timedelta
from decimal import Decimal, ROUND_UP

from django.contrib.auth import get_user_model
from django.db import transaction as db_transaction
from django.utils import timezone

from .models import Account, Budget, Category, Goal, Loan, LoanEMISchedule, LoanPayment, LoanType, Profile, Transaction


def seed_realistic_demo_data_for_user(user):
    if not user or not user.is_authenticated:
        return False
    if Transaction.objects.filter(user=user).exists():
        return False

    today = timezone.localdate()
    start_month = (today.replace(day=1) - timedelta(days=60)).replace(day=1)

    with db_transaction.atomic():
        profile, _ = Profile.objects.get_or_create(user=user)
        if not profile.bio:
            profile.bio = "Tracking monthly cashflow and savings goals."
            profile.save(update_fields=["bio"])

        account_map = {}
        account_specs = [
            ("Primary Bank", Account.TYPE_BANK, Decimal("5200.00")),
            ("Cash Wallet", Account.TYPE_CASH, Decimal("320.00")),
            ("Credit Card", Account.TYPE_CARD, Decimal("1800.00")),
            ("UPI", Account.TYPE_UPI, Decimal("450.00")),
        ]
        for name, acc_type, balance in account_specs:
            account, _ = Account.objects.get_or_create(
                user=user,
                name=name,
                defaults={"type": acc_type, "balance": balance},
            )
            account_map[name] = account

        category_map = {}
        category_specs = [
            ("Salary", "fa-wallet", "bg-emerald-500"),
            ("Food", "fa-utensils", "bg-rose-500"),
            ("Transport", "fa-car", "bg-sky-500"),
            ("Bills", "fa-file-invoice-dollar", "bg-indigo-500"),
            ("Shopping", "fa-bag-shopping", "bg-violet-500"),
            ("Investments", "fa-chart-line", "bg-cyan-600"),
        ]
        for name, icon, color in category_specs:
            category, _ = Category.objects.get_or_create(
                user=user,
                name=name,
                defaults={"icon": icon, "color": color},
            )
            category_map[name] = category

        budget_specs = [
            ("Food", Decimal("700.00")),
            ("Transport", Decimal("320.00")),
            ("Bills", Decimal("850.00")),
            ("Shopping", Decimal("450.00")),
        ]
        for month_offset in range(3):
            month_date = (start_month + timedelta(days=31 * month_offset)).replace(day=1)
            for category_name, amount in budget_specs:
                Budget.objects.get_or_create(
                    user=user,
                    category=category_map[category_name],
                    month=month_date.month,
                    year=month_date.year,
                    defaults={"amount": amount},
                )

        Goal.objects.get_or_create(
            user=user,
            name="Emergency Fund",
            defaults={
                "target_amount": Decimal("10000.00"),
                "saved_amount": Decimal("4200.00"),
                "deadline": today + timedelta(days=240),
            },
        )
        Goal.objects.get_or_create(
            user=user,
            name="Vacation 2026",
            defaults={
                "target_amount": Decimal("3500.00"),
                "saved_amount": Decimal("1250.00"),
                "deadline": today + timedelta(days=160),
            },
        )

        monthly_income = [Decimal("3200.00"), Decimal("3400.00"), Decimal("3600.00")]
        monthly_fixed_expense = [Decimal("640.00"), Decimal("650.00"), Decimal("670.00")]
        month_markers = [(start_month + timedelta(days=31 * idx)).replace(day=1) for idx in range(3)]
        for idx, month_start in enumerate(month_markers):
            salary_date = (month_start + timedelta(days=1))
            Transaction.objects.create(
                user=user,
                amount=monthly_income[idx],
                type=Transaction.TYPE_INCOME,
                category=category_map["Salary"],
                account=account_map["Primary Bank"],
                description="Monthly salary credit",
                date=salary_date,
            )

            expense_rows = [
                ("Food", Decimal("215.00"), "Groceries and essentials", "UPI", 6),
                ("Transport", Decimal("95.00"), "Fuel and commute", "Cash Wallet", 10),
                ("Bills", monthly_fixed_expense[idx], "Utilities and subscriptions", "Primary Bank", 14),
                ("Shopping", Decimal("120.00") + Decimal("10") * idx, "Online shopping", "Credit Card", 18),
                ("Investments", Decimal("300.00"), "SIP investment", "Primary Bank", 22),
            ]
            for cat_name, amount, description, account_name, day_offset in expense_rows:
                tx_date = month_start + timedelta(days=day_offset)
                if tx_date > today:
                    continue
                Transaction.objects.create(
                    user=user,
                    amount=amount,
                    type=Transaction.TYPE_EXPENSE,
                    category=category_map[cat_name],
                    account=account_map[account_name],
                    description=description,
                    date=tx_date,
                )

    return True


def seed_realistic_demo_data_for_all_users():
    User = get_user_model()
    seeded_count = 0
    for user in User.objects.all():
        if seed_realistic_demo_data_for_user(user):
            seeded_count += 1
    return seeded_count


DEFAULT_LOAN_TYPES = [
    {
        "name": "Personal",
        "description": "Quick unsecured loan for personal use.",
        "interest_rate": Decimal("12.50"),
        "min_amount": Decimal("10000.00"),
        "max_amount": Decimal("500000.00"),
        "tenure_options": [12, 24, 36, 48, 60],
        "required_fields": {
            "salary": {"type": "number", "required": True},
            "employment_type": {"type": "string", "required": True},
            "credit_score": {"type": "number", "required": True},
        },
    },
    {
        "name": "Home",
        "description": "Long-tenure financing for home purchase.",
        "interest_rate": Decimal("8.40"),
        "min_amount": Decimal("500000.00"),
        "max_amount": Decimal("10000000.00"),
        "tenure_options": [60, 120, 180, 240, 300],
        "required_fields": {
            "salary": {"type": "number", "required": True},
            "credit_score": {"type": "number", "required": True},
            "property_value": {"type": "number", "required": True},
            "down_payment": {"type": "number", "required": True},
        },
    },
    {
        "name": "Car",
        "description": "Vehicle financing with moderate tenure.",
        "interest_rate": Decimal("9.25"),
        "min_amount": Decimal("100000.00"),
        "max_amount": Decimal("2500000.00"),
        "tenure_options": [12, 24, 36, 48, 60, 72],
        "required_fields": {
            "salary": {"type": "number", "required": True},
            "credit_score": {"type": "number", "required": False},
            "vehicle_price": {"type": "number", "required": True},
        },
    },
    {
        "name": "Education",
        "description": "Structured funding for higher education.",
        "interest_rate": Decimal("10.10"),
        "min_amount": Decimal("50000.00"),
        "max_amount": Decimal("3000000.00"),
        "tenure_options": [12, 24, 36, 48, 60, 84],
        "required_fields": {
            "salary": {"type": "number", "required": True},
            "credit_score": {"type": "number", "required": False},
            "course_fee": {"type": "number", "required": True},
            "institution_name": {"type": "string", "required": True},
        },
    },
    {
        "name": "Business",
        "description": "Working capital support for business expansion.",
        "interest_rate": Decimal("13.20"),
        "min_amount": Decimal("50000.00"),
        "max_amount": Decimal("5000000.00"),
        "tenure_options": [12, 24, 36, 48, 60],
        "required_fields": {
            "salary": {"type": "number", "required": True},
            "credit_score": {"type": "number", "required": True},
            "business_vintage_years": {"type": "number", "required": True},
        },
    },
    {
        "name": "Gold",
        "description": "Short-tenure secured loan against pledged gold assets.",
        "interest_rate": Decimal("8.95"),
        "min_amount": Decimal("25000.00"),
        "max_amount": Decimal("2000000.00"),
        "tenure_options": [6, 12, 18, 24, 36],
        "required_fields": {
            "gold_weight_grams": {"type": "number", "required": True},
            "gold_purity_karat": {"type": "number", "required": True},
            "salary": {"type": "number", "required": False},
        },
    },
    {
        "name": "Two Wheeler",
        "description": "Affordable financing for scooters, bikes, and electric two-wheelers.",
        "interest_rate": Decimal("9.75"),
        "min_amount": Decimal("50000.00"),
        "max_amount": Decimal("500000.00"),
        "tenure_options": [12, 18, 24, 36, 48],
        "required_fields": {
            "salary": {"type": "number", "required": True},
            "vehicle_price": {"type": "number", "required": True},
            "credit_score": {"type": "number", "required": False},
        },
    },
    {
        "name": "Medical",
        "description": "Emergency and planned healthcare financing with fast approval.",
        "interest_rate": Decimal("10.75"),
        "min_amount": Decimal("20000.00"),
        "max_amount": Decimal("1500000.00"),
        "tenure_options": [6, 12, 24, 36, 48],
        "required_fields": {
            "salary": {"type": "number", "required": True},
            "hospital_name": {"type": "string", "required": True},
            "treatment_cost": {"type": "number", "required": True},
        },
    },
    {
        "name": "Travel",
        "description": "Flexible travel financing for holidays, relocation, or international trips.",
        "interest_rate": Decimal("11.90"),
        "min_amount": Decimal("25000.00"),
        "max_amount": Decimal("1000000.00"),
        "tenure_options": [6, 12, 18, 24, 36],
        "required_fields": {
            "salary": {"type": "number", "required": True},
            "trip_cost": {"type": "number", "required": True},
            "destination": {"type": "string", "required": True},
        },
    },
    {
        "name": "Consumer Durable",
        "description": "Low-ticket financing for electronics, appliances, and home upgrades.",
        "interest_rate": Decimal("10.25"),
        "min_amount": Decimal("15000.00"),
        "max_amount": Decimal("400000.00"),
        "tenure_options": [6, 9, 12, 18, 24],
        "required_fields": {
            "salary": {"type": "number", "required": True},
            "product_price": {"type": "number", "required": True},
            "merchant_name": {"type": "string", "required": True},
        },
    },
]


def seed_default_loan_types():
    for loan_type in DEFAULT_LOAN_TYPES:
        LoanType.objects.update_or_create(
            name=loan_type["name"],
            defaults=loan_type,
        )


def _coerce_schema_value(expected_type, value):
    if expected_type == "number":
        return Decimal(str(value))
    if expected_type == "string":
        return str(value).strip()
    if expected_type == "boolean":
        return bool(value)
    return value


def validate_dynamic_loan_inputs(loan_type, user_inputs):
    cleaned_inputs = {}
    errors = {}
    schema = loan_type.required_fields or {}
    for field_name, config in schema.items():
        value = user_inputs.get(field_name)
        if config.get("required") and value in (None, "", []):
            errors[field_name] = "This field is required."
            continue
        if value in (None, "", []):
            continue
        try:
            cleaned_inputs[field_name] = _coerce_schema_value(config.get("type"), value)
        except Exception:
            errors[field_name] = f"Invalid value for {config.get('type', 'field')}."
    if errors:
        raise ValueError(errors)
    return cleaned_inputs


def _json_safe_inputs(cleaned_inputs):
    safe_inputs = {}
    for key, value in cleaned_inputs.items():
        if isinstance(value, Decimal):
            safe_inputs[key] = float(value)
        else:
            safe_inputs[key] = value
    return safe_inputs


def calculate_emi(principal_amount, interest_rate, tenure_months):
    monthly_rate = (Decimal(interest_rate) / Decimal("100")) / Decimal("12")
    principal_amount = Decimal(principal_amount)
    if monthly_rate == 0:
        emi = principal_amount / tenure_months
    else:
        factor = (Decimal("1") + monthly_rate) ** tenure_months
        emi = principal_amount * monthly_rate * factor / (factor - Decimal("1"))
    return emi.quantize(Decimal("0.01"))


def _advance_month(current_date):
    year = current_date.year + (1 if current_date.month == 12 else 0)
    month = 1 if current_date.month == 12 else current_date.month + 1
    day = min(current_date.day, monthrange(year, month)[1])
    return current_date.replace(year=year, month=month, day=day)


def build_emi_schedule(loan):
    emi_amount = calculate_emi(loan.principal_amount, loan.interest_rate, loan.term_months)
    monthly_rate = (loan.interest_rate / Decimal("100")) / Decimal("12")
    due_date = loan.start_date
    balance = loan.principal_amount
    rows = []
    for installment in range(1, loan.term_months + 1):
        interest_component = (balance * monthly_rate).quantize(Decimal("0.01")) if monthly_rate else Decimal("0.00")
        principal_component = (emi_amount - interest_component).quantize(Decimal("0.01"))
        if installment == loan.term_months:
            principal_component = balance
            emi_amount = (principal_component + interest_component).quantize(Decimal("0.01"))
        closing_balance = max((balance - principal_component).quantize(Decimal("0.01")), Decimal("0.00"))
        rows.append(
            LoanEMISchedule(
                loan=loan,
                installment_number=installment,
                due_date=due_date,
                opening_balance=balance,
                emi_amount=emi_amount,
                principal_component=principal_component,
                interest_component=interest_component,
                closing_balance=closing_balance,
            )
        )
        balance = closing_balance
        due_date = _advance_month(due_date)
    return rows


def evaluate_eligibility(loan, loan_type, user_inputs):
    salary = Decimal(str(user_inputs.get("salary", 0) or 0))
    credit_score = Decimal(str(user_inputs.get("credit_score", 0) or 0))
    vehicle_price = Decimal(str(user_inputs.get("vehicle_price", 0) or 0))
    property_value = Decimal(str(user_inputs.get("property_value", 0) or 0))
    down_payment = Decimal(str(user_inputs.get("down_payment", 0) or 0))
    treatment_cost = Decimal(str(user_inputs.get("treatment_cost", 0) or 0))
    trip_cost = Decimal(str(user_inputs.get("trip_cost", 0) or 0))
    product_price = Decimal(str(user_inputs.get("product_price", 0) or 0))
    gold_weight = Decimal(str(user_inputs.get("gold_weight_grams", 0) or 0))
    gold_purity = Decimal(str(user_inputs.get("gold_purity_karat", 0) or 0))
    rules = {
        "Personal": [(salary > Decimal("25000")), (credit_score > Decimal("650"))],
        "Home": [(salary > Decimal("50000")), (credit_score > Decimal("700")), (down_payment >= property_value * Decimal("0.10"))],
        "Car": [(salary > Decimal("30000")), (vehicle_price >= loan.principal_amount)],
        "Education": [(salary > Decimal("20000"))],
        "Business": [(salary > Decimal("40000")), (credit_score > Decimal("680"))],
        "Gold": [(gold_weight > 0), (gold_purity >= Decimal("18"))],
        "Two Wheeler": [(salary > Decimal("20000")), (vehicle_price >= loan.principal_amount)],
        "Medical": [(salary > Decimal("18000")), (treatment_cost >= loan.principal_amount)],
        "Travel": [(salary > Decimal("25000")), (trip_cost >= loan.principal_amount)],
        "Consumer Durable": [(salary > Decimal("15000")), (product_price >= loan.principal_amount)],
    }
    checks = rules.get(loan_type.name, [])
    is_eligible = all(checks) if checks else True
    score = 50
    if salary:
        score += min(int(salary / Decimal("5000")), 30)
    if credit_score:
        score += min(max(int((credit_score - Decimal("600")) / Decimal("10")), 0), 20)
    loan.risk_score = min(score, 100)
    loan.eligibility_status = Loan.ELIGIBILITY_ELIGIBLE if is_eligible else Loan.ELIGIBILITY_REJECTED
    loan.decision_notes = "Eligibility checks passed." if is_eligible else "Eligibility rules not met."
    return is_eligible


def create_loan_application(*, user, loan_type, principal_amount, tenure_months, user_inputs):
    cleaned_inputs = validate_dynamic_loan_inputs(loan_type, user_inputs)
    if Decimal(principal_amount) < loan_type.min_amount or Decimal(principal_amount) > loan_type.max_amount:
        raise ValueError({"principal_amount": "Requested amount is outside the allowed range."})
    if int(tenure_months) not in loan_type.tenure_options:
        raise ValueError({"tenure_months": "Selected tenure is not available for this loan type."})

    with db_transaction.atomic():
        loan = Loan.objects.create(
            user=user,
            loan_type=loan_type,
            name=f"{loan_type.name} Loan",
            principal_amount=Decimal(principal_amount),
            interest_rate=loan_type.interest_rate,
            user_inputs=_json_safe_inputs(cleaned_inputs),
            amount=Decimal(principal_amount),
            annual_rate=loan_type.interest_rate,
            term_months=int(tenure_months),
            status=Loan.STATUS_PENDING,
        )
        evaluate_eligibility(loan, loan_type, cleaned_inputs)
        loan.save(update_fields=["risk_score", "eligibility_status", "decision_notes"])
    return loan


def approve_loan(loan):
    if loan.eligibility_status != Loan.ELIGIBILITY_ELIGIBLE:
        raise ValueError("Only eligible loans can be approved.")
    if loan.status not in {Loan.STATUS_PENDING, Loan.STATUS_APPROVED}:
        raise ValueError("Loan cannot be approved in its current state.")

    with db_transaction.atomic():
        loan.interest_rate = loan.interest_rate or loan.loan_type.interest_rate
        loan.annual_rate = loan.interest_rate
        loan.amount = loan.principal_amount
        loan.monthly_payment = calculate_emi(loan.principal_amount, loan.interest_rate, loan.term_months)
        loan.total_payment = (loan.monthly_payment * loan.term_months).quantize(Decimal("0.01"))
        loan.total_interest = (loan.total_payment - loan.principal_amount).quantize(Decimal("0.01"))
        loan.status = Loan.STATUS_ACTIVE
        loan.approved_at = timezone.now()
        loan.next_due_date = loan.start_date
        loan.save(
            update_fields=[
                "interest_rate",
                "annual_rate",
                "amount",
                "monthly_payment",
                "total_payment",
                "total_interest",
                "status",
                "approved_at",
                "next_due_date",
            ]
        )
        loan.emi_schedule.all().delete()
        LoanEMISchedule.objects.bulk_create(build_emi_schedule(loan))
    return loan


def reject_loan(loan, reason="Loan rejected."):
    loan.status = Loan.STATUS_REJECTED
    loan.eligibility_status = Loan.ELIGIBILITY_REJECTED
    loan.decision_notes = reason
    loan.save(update_fields=["status", "eligibility_status", "decision_notes"])
    return loan


def record_loan_payment(loan, amount):
    amount = Decimal(amount)
    if amount <= 0:
        raise ValueError("Payment amount must be greater than zero.")
    if loan.status != Loan.STATUS_ACTIVE:
        raise ValueError("Payments are allowed only for active loans.")

    with db_transaction.atomic():
        loan.total_paid = min(loan.total_payment, loan.total_paid + amount)
        next_schedule = loan.emi_schedule.filter(is_paid=False).order_by("installment_number").first()
        payment = LoanPayment.objects.create(loan=loan, schedule_item=next_schedule, amount=amount)
        if next_schedule and amount >= next_schedule.emi_amount:
            next_schedule.is_paid = True
            next_schedule.save(update_fields=["is_paid"])
        upcoming = loan.emi_schedule.filter(is_paid=False).order_by("installment_number").first()
        loan.next_due_date = upcoming.due_date if upcoming else None
        if loan.total_paid >= loan.total_payment:
            loan.status = Loan.STATUS_CLOSED
        loan.save(update_fields=["total_paid", "next_due_date", "status"])
    return payment
