from decimal import Decimal

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.db import models
from django.db.models import Sum
from django.utils import timezone


class Account(models.Model):
    TYPE_CASH = "cash"
    TYPE_BANK = "bank"
    TYPE_CARD = "credit_card"
    TYPE_UPI = "upi"
    TYPE_CHOICES = [
        (TYPE_CASH, "Cash"),
        (TYPE_BANK, "Bank"),
        (TYPE_CARD, "Credit Card"),
        (TYPE_UPI, "UPI"),
    ]

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="accounts")
    name = models.CharField(max_length=100)
    balance = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    type = models.CharField(max_length=20, choices=TYPE_CHOICES, default=TYPE_BANK)
    bank_name = models.CharField(max_length=120, blank=True)
    account_number = models.CharField(max_length=40, blank=True)
    ifsc_code = models.CharField(max_length=20, blank=True)
    upi_id = models.CharField(max_length=120, blank=True)
    phone_number = models.CharField(max_length=20, blank=True)
    card_holder_name = models.CharField(max_length=120, blank=True)
    card_network = models.CharField(max_length=30, blank=True)
    card_last4 = models.CharField(max_length=4, blank=True)
    card_cvv = models.CharField(max_length=4, blank=True)
    card_expiry = models.CharField(max_length=7, blank=True)
    pin_hash = models.CharField(max_length=128, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        unique_together = ("user", "name")

    def __str__(self):
        return f"{self.name} ({self.get_type_display()})"

    def set_pin(self, pin):
        self.pin_hash = make_password(pin)

    def check_pin(self, pin):
        if not self.pin_hash:
            return False
        return check_password(pin or "", self.pin_hash)


class Category(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="categories")
    name = models.CharField(max_length=60)
    icon = models.CharField(max_length=40, default="fa-receipt")
    color = models.CharField(max_length=20, default="bg-sky-500")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        unique_together = ("user", "name")

    def __str__(self):
        return self.name


class Transaction(models.Model):
    TYPE_INCOME = "income"
    TYPE_EXPENSE = "expense"
    TYPE_CHOICES = [
        (TYPE_INCOME, "Income"),
        (TYPE_EXPENSE, "Expense"),
    ]
    RECUR_NONE = "none"
    RECUR_DAILY = "daily"
    RECUR_WEEKLY = "weekly"
    RECUR_MONTHLY = "monthly"
    RECUR_YEARLY = "yearly"
    RECUR_CHOICES = [
        (RECUR_NONE, "None"),
        (RECUR_DAILY, "Daily"),
        (RECUR_WEEKLY, "Weekly"),
        (RECUR_MONTHLY, "Monthly"),
        (RECUR_YEARLY, "Yearly"),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="transactions",
        null=True,
        blank=True,
    )
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    type = models.CharField(max_length=10, choices=TYPE_CHOICES, default=TYPE_EXPENSE)
    category = models.ForeignKey(Category, on_delete=models.SET_NULL, null=True, blank=True, related_name="transactions")
    account = models.ForeignKey(Account, on_delete=models.SET_NULL, null=True, blank=True, related_name="transactions")
    description = models.CharField(max_length=255)
    date = models.DateField(default=timezone.localdate)
    is_recurring = models.BooleanField(default=False)
    recurring_frequency = models.CharField(max_length=10, choices=RECUR_CHOICES, default=RECUR_NONE)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date", "-created_at"]

    def __str__(self):
        return f"{self.description} - {self.amount}"


class Budget(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="budgets")
    category = models.ForeignKey(Category, on_delete=models.CASCADE, related_name="budgets")
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    month = models.PositiveSmallIntegerField()
    year = models.PositiveSmallIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-year", "-month", "category__name"]
        unique_together = ("user", "category", "month", "year")

    def __str__(self):
        return f"{self.category.name} {self.month}/{self.year}"

    @property
    def spent_amount(self):
        total = (
            Transaction.objects.filter(
                user=self.user,
                category=self.category,
                type=Transaction.TYPE_EXPENSE,
                date__year=self.year,
                date__month=self.month,
            ).aggregate(total=Sum("amount"))["total"]
            or Decimal("0")
        )
        return total

    @property
    def remaining_amount(self):
        return self.amount - self.spent_amount

    @property
    def progress_percent(self):
        if self.amount <= 0:
            return 0
        percent = (self.spent_amount / self.amount) * 100
        return min(100, round(percent, 2))


class Goal(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="goals")
    name = models.CharField(max_length=120)
    target_amount = models.DecimalField(max_digits=12, decimal_places=2)
    saved_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    deadline = models.DateField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["deadline", "-created_at"]

    def __str__(self):
        return self.name

    @property
    def completion_percent(self):
        if self.target_amount <= 0:
            return 0
        percent = (self.saved_amount / self.target_amount) * 100
        return min(100, round(percent, 2))


class SavingsJar(models.Model):
    FREQ_NONE = "none"
    FREQ_WEEKLY = "weekly"
    FREQ_MONTHLY = "monthly"
    FREQ_CHOICES = [
        (FREQ_NONE, "Manual only"),
        (FREQ_WEEKLY, "Weekly"),
        (FREQ_MONTHLY, "Monthly"),
    ]

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="savings_jars")
    name = models.CharField(max_length=120, default="Savings Jar")
    balance = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    target_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    source_account = models.ForeignKey(
        Account,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="auto_savings_jars",
    )
    auto_transfer_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    auto_transfer_frequency = models.CharField(max_length=10, choices=FREQ_CHOICES, default=FREQ_NONE)
    next_auto_transfer_on = models.DateField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name", "id"]
        unique_together = ("user", "name")

    def __str__(self):
        return f"{self.user.username} - {self.name}"

    @property
    def progress_percent(self):
        if self.target_amount <= 0:
            return 0
        percent = (self.balance / self.target_amount) * 100
        return min(100, round(percent, 2))


class SavingsJarEntry(models.Model):
    TYPE_DEPOSIT = "deposit"
    TYPE_WITHDRAW = "withdraw"
    TYPE_CHOICES = [
        (TYPE_DEPOSIT, "Deposit"),
        (TYPE_WITHDRAW, "Withdraw"),
    ]

    jar = models.ForeignKey(SavingsJar, on_delete=models.CASCADE, related_name="entries")
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    entry_type = models.CharField(max_length=10, choices=TYPE_CHOICES, default=TYPE_DEPOSIT)
    account = models.ForeignKey(Account, on_delete=models.SET_NULL, null=True, blank=True, related_name="savings_jar_entries")
    note = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.jar.name}: {self.amount}"


class Profile(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="profile")
    avatar = models.FileField(upload_to="avatars/", blank=True, null=True)
    bio = models.TextField(blank=True)
    transfer_handle = models.CharField(max_length=40, unique=True, blank=True, null=True)
    qr_display_name = models.CharField(max_length=120, blank=True)
    share_avatar_in_qr = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Profile - {self.user.username}"


class Beneficiary(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="beneficiaries")
    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="saved_by_users")
    nickname = models.CharField(max_length=120, blank=True)
    is_favorite = models.BooleanField(default=True)
    last_used_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-is_favorite", "-last_used_at", "account__name"]
        unique_together = ("user", "account")

    def __str__(self):
        return f"{self.user.username} -> {self.account.name}"


class PaymentRequest(models.Model):
    STATUS_PENDING = "pending"
    STATUS_APPROVED = "approved"
    STATUS_DECLINED = "declined"
    STATUS_CANCELLED = "cancelled"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_APPROVED, "Approved"),
        (STATUS_DECLINED, "Declined"),
        (STATUS_CANCELLED, "Cancelled"),
    ]

    requester = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="outgoing_payment_requests")
    payer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="incoming_payment_requests")
    recipient_account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="payment_requests_to_receive")
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    note = models.CharField(max_length=255, blank=True)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=STATUS_PENDING)
    approved_from_account = models.ForeignKey(
        Account,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approved_payment_requests",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"Request {self.requester} -> {self.payer} ({self.amount})"


class Notification(models.Model):
    TYPE_INFO = "info"
    TYPE_SUCCESS = "success"
    TYPE_WARNING = "warning"
    TYPE_CHOICES = [
        (TYPE_INFO, "Info"),
        (TYPE_SUCCESS, "Success"),
        (TYPE_WARNING, "Warning"),
    ]

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notifications")
    title = models.CharField(max_length=120)
    message = models.CharField(max_length=255)
    level = models.CharField(max_length=10, choices=TYPE_CHOICES, default=TYPE_INFO)
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.user.username}: {self.title}"


class LoanType(models.Model):
    name = models.CharField(max_length=60, unique=True)
    description = models.TextField(blank=True)
    interest_rate = models.DecimalField(max_digits=6, decimal_places=2)
    max_amount = models.DecimalField(max_digits=12, decimal_places=2)
    min_amount = models.DecimalField(max_digits=12, decimal_places=2)
    tenure_options = models.JSONField(default=list, blank=True)
    required_fields = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Loan(models.Model):
    ELIGIBILITY_PENDING = "pending"
    ELIGIBILITY_ELIGIBLE = "eligible"
    ELIGIBILITY_REJECTED = "rejected"
    ELIGIBILITY_CHOICES = [
        (ELIGIBILITY_PENDING, "Pending"),
        (ELIGIBILITY_ELIGIBLE, "Eligible"),
        (ELIGIBILITY_REJECTED, "Rejected"),
    ]
    STATUS_ACTIVE = "active"
    STATUS_APPROVED = "approved"
    STATUS_PAID = "paid"
    STATUS_PENDING = "pending"
    STATUS_REJECTED = "rejected"
    STATUS_CLOSED = "closed"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_APPROVED, "Approved"),
        (STATUS_REJECTED, "Rejected"),
        (STATUS_ACTIVE, "Active"),
        (STATUS_PAID, "Paid"),
        (STATUS_CLOSED, "Closed"),
    ]

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="loans")
    loan_type = models.ForeignKey("LoanType", on_delete=models.SET_NULL, null=True, blank=True, related_name="loans")
    name = models.CharField(max_length=120, default="Personal Loan")
    principal_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    interest_rate = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal("0.00"))
    user_inputs = models.JSONField(default=dict, blank=True)
    eligibility_status = models.CharField(max_length=10, choices=ELIGIBILITY_CHOICES, default=ELIGIBILITY_PENDING)
    risk_score = models.PositiveSmallIntegerField(default=0)
    decision_notes = models.CharField(max_length=255, blank=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    annual_rate = models.DecimalField(max_digits=6, decimal_places=2)
    term_months = models.PositiveIntegerField()
    monthly_payment = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    total_payment = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    total_interest = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    total_paid = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    disbursement_account = models.ForeignKey(
        Account,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="loan_disbursements",
    )
    disbursement_bank_name = models.CharField(max_length=120, blank=True)
    disbursement_account_number = models.CharField(max_length=40, blank=True)
    disbursement_ifsc_code = models.CharField(max_length=20, blank=True)
    auto_pay_enabled = models.BooleanField(default=False)
    start_date = models.DateField(default=timezone.localdate)
    next_due_date = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_PENDING)
    approved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.user.username} - {self.name}"

    @property
    def remaining_balance(self):
        remaining = self.total_payment - self.total_paid
        return remaining if remaining > 0 else Decimal("0.00")

    @property
    def progress_percent(self):
        if self.total_payment <= 0:
            return 0
        percent = (self.total_paid / self.total_payment) * 100
        return min(100, round(percent, 2))


class LoanEMISchedule(models.Model):
    loan = models.ForeignKey(Loan, on_delete=models.CASCADE, related_name="emi_schedule")
    installment_number = models.PositiveIntegerField()
    due_date = models.DateField()
    opening_balance = models.DecimalField(max_digits=12, decimal_places=2)
    emi_amount = models.DecimalField(max_digits=12, decimal_places=2)
    principal_component = models.DecimalField(max_digits=12, decimal_places=2)
    interest_component = models.DecimalField(max_digits=12, decimal_places=2)
    closing_balance = models.DecimalField(max_digits=12, decimal_places=2)
    is_paid = models.BooleanField(default=False)

    class Meta:
        ordering = ["installment_number"]
        unique_together = ("loan", "installment_number")

    def __str__(self):
        return f"{self.loan.name} EMI {self.installment_number}"


class LoanPayment(models.Model):
    loan = models.ForeignKey(Loan, on_delete=models.CASCADE, related_name="payments")
    schedule_item = models.ForeignKey(LoanEMISchedule, on_delete=models.SET_NULL, null=True, blank=True, related_name="payments")
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    paid_on = models.DateField(default=timezone.localdate)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-paid_on", "-created_at"]

    def __str__(self):
        return f"{self.loan.name} payment {self.amount}"
