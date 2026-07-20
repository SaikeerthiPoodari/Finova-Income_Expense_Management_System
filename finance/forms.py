from datetime import date
from decimal import Decimal
from urllib.parse import parse_qs, urlparse

from django import forms
from django.contrib.auth.models import User
from django.core import signing
from django.core.exceptions import ValidationError

from .models import Beneficiary, Account, Budget, Category, Goal, Loan, LoanType, PaymentRequest, Profile, SavingsJar, Transaction

INDIAN_BANK_NAMES = [
    "AU Small Finance Bank",
    "Axis Bank",
    "Bandhan Bank",
    "Bank of Baroda",
    "Bank of India",
    "Bank of Maharashtra",
    "Canara Bank",
    "Central Bank of India",
    "City Union Bank",
    "CSB Bank",
    "DCB Bank",
    "Dhanlaxmi Bank",
    "Equitas Small Finance Bank",
    "ESAF Small Finance Bank",
    "Federal Bank",
    "HDFC Bank",
    "ICICI Bank",
    "IDBI Bank",
    "IDFC FIRST Bank",
    "Indian Bank",
    "Indian Overseas Bank",
    "IndusInd Bank",
    "Jammu & Kashmir Bank",
    "Karnataka Bank",
    "Karur Vysya Bank",
    "Kotak Mahindra Bank",
    "Nainital Bank",
    "Punjab & Sind Bank",
    "Punjab National Bank",
    "RBL Bank",
    "South Indian Bank",
    "State Bank of India",
    "Tamilnad Mercantile Bank",
    "UCO Bank",
    "Ujjivan Small Finance Bank",
    "Union Bank of India",
    "Utkarsh Small Finance Bank",
    "YES Bank",
    "Airtel Payments Bank",
    "Fino Payments Bank",
    "India Post Payments Bank",
    "Jio Payments Bank",
    "NSDL Payments Bank",
    "Paytm Payments Bank",
]

_INDIAN_BANK_LOOKUP = {name.lower(): name for name in INDIAN_BANK_NAMES}
INDIAN_BANK_ALIASES = {
    "State Bank of India": ["SBI"],
    "Punjab National Bank": ["PNB"],
    "Bank of Baroda": ["BOB"],
    "Bank of India": ["BOI"],
    "Canara Bank": ["CANARA"],
    "Central Bank of India": ["CBI"],
    "Union Bank of India": ["UBI"],
    "Indian Overseas Bank": ["IOB"],
    "Indian Bank": ["IB"],
    "UCO Bank": ["UCO"],
    "IDFC FIRST Bank": ["IDFC", "IDFC FIRST"],
    "IDBI Bank": ["IDBI"],
    "ICICI Bank": ["ICICI"],
    "HDFC Bank": ["HDFC"],
    "Axis Bank": ["AXIS"],
    "Kotak Mahindra Bank": ["KOTAK"],
    "YES Bank": ["YES"],
    "RBL Bank": ["RBL"],
    "Federal Bank": ["FEDERAL"],
    "South Indian Bank": ["SIB"],
    "Jammu & Kashmir Bank": ["J&K BANK", "JK BANK"],
    "Tamilnad Mercantile Bank": ["TMB"],
    "Karur Vysya Bank": ["KVB"],
}

INDIAN_BANK_DOMAINS = {
    "AU Small Finance Bank": "aubank.in",
    "Axis Bank": "axisbank.com",
    "Bandhan Bank": "bandhanbank.com",
    "Bank of Baroda": "bankofbaroda.in",
    "Bank of India": "bankofindia.co.in",
    "Bank of Maharashtra": "bankofmaharashtra.in",
    "Canara Bank": "canarabank.com",
    "Central Bank of India": "centralbankofindia.co.in",
    "City Union Bank": "cityunionbank.com",
    "CSB Bank": "csbbank.co.in",
    "DCB Bank": "dcbbank.com",
    "Dhanlaxmi Bank": "dhanbank.com",
    "Equitas Small Finance Bank": "equitasbank.com",
    "ESAF Small Finance Bank": "esafbank.com",
    "Federal Bank": "federalbank.co.in",
    "HDFC Bank": "hdfcbank.com",
    "ICICI Bank": "icicibank.com",
    "IDBI Bank": "idbibank.in",
    "IDFC FIRST Bank": "idfcfirstbank.com",
    "Indian Bank": "indianbank.in",
    "Indian Overseas Bank": "iob.in",
    "IndusInd Bank": "indusind.com",
    "Jammu & Kashmir Bank": "jkbank.com",
    "Karnataka Bank": "karnatakabank.com",
    "Karur Vysya Bank": "kvb.co.in",
    "Kotak Mahindra Bank": "kotak.com",
    "Nainital Bank": "nainitalbank.co.in",
    "Punjab & Sind Bank": "punjabandsindbank.co.in",
    "Punjab National Bank": "pnbindia.in",
    "RBL Bank": "rblbank.com",
    "South Indian Bank": "southindianbank.com",
    "State Bank of India": "sbi.co.in",
    "Tamilnad Mercantile Bank": "tmbnet.in",
    "UCO Bank": "ucobank.com",
    "Ujjivan Small Finance Bank": "ujjivansfb.in",
    "Union Bank of India": "unionbankofindia.co.in",
    "Utkarsh Small Finance Bank": "utkarsh.bank",
    "YES Bank": "yesbank.in",
    "Airtel Payments Bank": "airtel.in",
    "Fino Payments Bank": "finobank.com",
    "India Post Payments Bank": "ippbonline.com",
    "Jio Payments Bank": "jpbank.com",
    "NSDL Payments Bank": "nsdlbank.co.in",
    "Paytm Payments Bank": "paytmbank.com",
}


def _favicon_url(domain):
    return f"https://www.google.com/s2/favicons?domain={domain}&sz=64"


INDIAN_BANK_OPTIONS = [
    {
        "name": bank_name,
        "logo_url": _favicon_url(INDIAN_BANK_DOMAINS.get(bank_name, "rbi.org.in")),
        "search_text": " ".join([bank_name] + INDIAN_BANK_ALIASES.get(bank_name, [])).lower(),
    }
    for bank_name in INDIAN_BANK_NAMES
]

for bank_name, aliases in INDIAN_BANK_ALIASES.items():
    for alias in aliases:
        _INDIAN_BANK_LOOKUP[alias.lower()] = bank_name


class TransactionForm(forms.ModelForm):
    new_category_name = forms.CharField(max_length=60, required=False)
    new_category_icon = forms.CharField(max_length=40, required=False, initial="fa-receipt")
    new_category_color = forms.CharField(max_length=20, required=False, initial="bg-sky-500")
    account_pin = forms.CharField(max_length=6, required=False, widget=forms.PasswordInput(render_value=False))
    confirm_over_budget = forms.BooleanField(required=False, widget=forms.HiddenInput())

    class Meta:
        model = Transaction
        fields = [
            "amount",
            "type",
            "category",
            "new_category_name",
            "new_category_icon",
            "new_category_color",
            "account",
            "account_pin",
            "description",
            "date",
            "is_recurring",
            "recurring_frequency",
        ]
        widgets = {
            "date": forms.DateInput(attrs={"type": "date"}),
        }

    def __init__(self, *args, **kwargs):
        self.user = kwargs.pop("user")
        super().__init__(*args, **kwargs)
        self.fields["category"].queryset = Category.objects.filter(user=self.user)
        self.fields["account"].queryset = Account.objects.filter(user=self.user)
        self.fields["new_category_name"].label = "Or Add New Category"
        self.fields["new_category_icon"].label = "New Category Icon"
        self.fields["new_category_color"].label = "New Category Color"
        self.fields["account_pin"].label = "Account PIN"
        self.fields["confirm_over_budget"].initial = False

    def clean_amount(self):
        amount = self.cleaned_data["amount"]
        if amount <= Decimal("0"):
            raise ValidationError("Amount must be greater than zero.")
        return amount

    def clean(self):
        cleaned = super().clean()
        category = cleaned.get("category")
        new_category_name = (cleaned.get("new_category_name") or "").strip()
        account = cleaned.get("account")
        account_pin = (cleaned.get("account_pin") or "").strip()
        if not category and not new_category_name:
            raise ValidationError("Choose a category or add a new one.")
        if account and account.pin_hash:
            if not account_pin:
                self.add_error("account_pin", "Account PIN is required.")
            elif not account.check_pin(account_pin):
                self.add_error("account_pin", "Invalid account PIN.")
        return cleaned


class AccountForm(forms.ModelForm):
    pin = forms.CharField(max_length=6, min_length=4, widget=forms.PasswordInput(render_value=False))
    confirm_pin = forms.CharField(max_length=6, min_length=4, widget=forms.PasswordInput(render_value=False))

    class Meta:
        model = Account
        fields = [
            "name",
            "type",
            "balance",
            "bank_name",
            "account_number",
            "ifsc_code",
            "upi_id",
            "phone_number",
            "card_holder_name",
            "card_last4",
            "card_cvv",
            "card_expiry",
        ]

    def clean_balance(self):
        amount = self.cleaned_data["balance"]
        if amount < Decimal("0"):
            raise ValidationError("Opening balance cannot be negative.")
        return amount

    def clean(self):
        cleaned = super().clean()
        acc_type = cleaned.get("type") or getattr(self, "forced_type", None)
        raw_bank_name = (cleaned.get("bank_name") or "").strip()
        normalized_bank = _INDIAN_BANK_LOOKUP.get(raw_bank_name.lower())
        bank_name = normalized_bank or raw_bank_name
        cleaned["bank_name"] = bank_name
        account_number = (cleaned.get("account_number") or "").strip()
        ifsc_code = (cleaned.get("ifsc_code") or "").strip()
        upi_id = (cleaned.get("upi_id") or "").strip()
        phone_number = (cleaned.get("phone_number") or "").strip()
        card_holder_name = (cleaned.get("card_holder_name") or "").strip()
        card_last4 = (cleaned.get("card_last4") or "").strip()
        card_expiry = (cleaned.get("card_expiry") or "").strip()
        card_cvv = (cleaned.get("card_cvv") or "").strip()
        pin = (cleaned.get("pin") or "").strip()
        confirm_pin = (cleaned.get("confirm_pin") or "").strip()

        if not pin.isdigit() or len(pin) < 4 or len(pin) > 6:
            self.add_error("pin", "PIN must be 4 to 6 digits.")
        if pin != confirm_pin:
            self.add_error("confirm_pin", "PIN and confirm PIN must match.")

        if acc_type in {Account.TYPE_BANK, Account.TYPE_UPI, Account.TYPE_CARD} and not phone_number:
            self.add_error("phone_number", "Phone number is required for notifications.")

        if acc_type == Account.TYPE_BANK:
            if not bank_name:
                self.add_error("bank_name", "Bank name is required.")
            elif not normalized_bank:
                self.add_error("bank_name", "Select a bank from the Indian banks dropdown.")
            if not account_number:
                self.add_error("account_number", "Account number is required.")
            if not ifsc_code:
                self.add_error("ifsc_code", "IFSC code is required.")

        if acc_type == Account.TYPE_UPI and not upi_id:
            self.add_error("upi_id", "UPI ID is required for UPI accounts.")

        if acc_type == Account.TYPE_CARD:
            if bank_name and not normalized_bank:
                self.add_error("bank_name", "Select a bank from the Indian banks dropdown.")
            if not card_holder_name:
                self.add_error("card_holder_name", "Card holder name is required.")
            if len(card_last4) != 4 or not card_last4.isdigit():
                self.add_error("card_last4", "Enter the last 4 digits of the card.")
            if len(card_cvv) not in {3, 4} or not card_cvv.isdigit():
                self.add_error("card_cvv", "Enter a valid CVV.")
            if not card_expiry:
                self.add_error("card_expiry", "Card expiry is required (MM/YY).")

        return cleaned

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["bank_name"].widget.attrs.update(
            {
                "placeholder": "Search and select bank",
                "autocomplete": "off",
            }
        )
        self.fields["pin"].label = "Set Account PIN"
        self.fields["confirm_pin"].label = "Confirm Account PIN"
        self.fields["card_cvv"].label = "Card CVV"


class CategoryForm(forms.ModelForm):
    class Meta:
        model = Category
        fields = ["name", "icon", "color"]


class BudgetForm(forms.Form):
    ALL_CATEGORIES = "__all__"

    category = forms.ChoiceField()
    amount = forms.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0.01"))
    month = forms.IntegerField(min_value=1, max_value=12)
    year = forms.IntegerField(min_value=2000, max_value=3000)

    def __init__(self, *args, **kwargs):
        user = kwargs.pop("user")
        super().__init__(*args, **kwargs)
        category_choices = [(self.ALL_CATEGORIES, "All Categories")]
        category_choices.extend((str(category.id), category.name) for category in Category.objects.filter(user=user))
        self.fields["category"].choices = category_choices
        today = date.today()
        self.fields["month"].initial = today.month
        self.fields["year"].initial = today.year


class GoalForm(forms.ModelForm):
    class Meta:
        model = Goal
        fields = ["name", "target_amount", "saved_amount", "deadline"]
        widgets = {
            "deadline": forms.DateInput(attrs={"type": "date"}),
        }


class GoalContributionForm(forms.Form):
    amount = forms.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0.01"))


class CardAccountForm(AccountForm):
    class Meta(AccountForm.Meta):
        fields = [
            "name",
            "bank_name",
            "phone_number",
            "card_holder_name",
            "card_last4",
            "card_cvv",
            "card_expiry",
            "balance",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.forced_type = Account.TYPE_CARD

    def clean(self):
        cleaned = super().clean()
        cleaned["type"] = Account.TYPE_CARD
        return cleaned


class TransferForm(forms.Form):
    from_account = forms.ModelChoiceField(queryset=Account.objects.none())
    to_account = forms.ModelChoiceField(queryset=Account.objects.none())
    account_pin = forms.CharField(max_length=6, required=False, widget=forms.PasswordInput(render_value=False))
    amount = forms.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0.01"))
    description = forms.CharField(max_length=255, required=False)

    def __init__(self, *args, **kwargs):
        user = kwargs.pop("user")
        super().__init__(*args, **kwargs)
        accounts = Account.objects.filter(user=user)
        self.fields["from_account"].queryset = accounts
        self.fields["to_account"].queryset = accounts
        self.fields["account_pin"].label = "From Account PIN"

    def clean(self):
        cleaned = super().clean()
        from_account = cleaned.get("from_account")
        to_account = cleaned.get("to_account")
        amount = cleaned.get("amount")
        if from_account and to_account and from_account.id == to_account.id:
            raise ValidationError("Select different accounts for transfer.")
        if from_account and amount and from_account.balance < amount:
            raise ValidationError("Insufficient balance in source account.")
        account_pin = (cleaned.get("account_pin") or "").strip()
        if from_account and from_account.pin_hash:
            if not account_pin:
                self.add_error("account_pin", "Account PIN is required.")
            elif not from_account.check_pin(account_pin):
                self.add_error("account_pin", "Invalid account PIN.")
        return cleaned


class QRPaymentForm(forms.Form):
    from_account = forms.ModelChoiceField(queryset=Account.objects.none())
    account_pin = forms.CharField(max_length=6, required=False, widget=forms.PasswordInput(render_value=False))
    amount = forms.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0.01"))
    qr_payload = forms.CharField(widget=forms.HiddenInput(), required=False)

    def __init__(self, *args, **kwargs):
        self.user = kwargs.pop("user")
        super().__init__(*args, **kwargs)
        self.fields["from_account"].queryset = Account.objects.filter(user=self.user)
        self.fields["account_pin"].label = "From Account PIN"

    @staticmethod
    def parse_finova_payload(payload):
        payload = (payload or "").strip()
        if not payload:
            return {}
        parsed = urlparse(payload)
        if parsed.scheme.lower() != "finova" or parsed.netloc.lower() != "pay":
            return {}
        params = parse_qs(parsed.query)
        token = (params.get("token", [""])[0] or "").strip()
        if not token:
            return {}
        try:
            data = signing.loads(token, salt="finova-user-payment-qr", max_age=60 * 60 * 24 * 30)
        except signing.BadSignature:
            return {}
        return {
            "account_id": data.get("account_id"),
            "recipient_username": (params.get("user", [""])[0] or "").strip(),
            "recipient_account_name": (params.get("account", [""])[0] or "").strip(),
        }

    def clean(self):
        cleaned = super().clean()
        from_account = cleaned.get("from_account")
        account_pin = (cleaned.get("account_pin") or "").strip()
        amount = cleaned.get("amount")
        qr_payload = cleaned.get("qr_payload")

        parsed = self.parse_finova_payload(qr_payload)
        recipient_account = None
        if parsed.get("account_id"):
            recipient_account = Account.objects.select_related("user").filter(pk=parsed["account_id"]).first()

        if not recipient_account:
            raise ValidationError("Scan a valid Finova user QR code.")

        cleaned["recipient_account_obj"] = recipient_account
        cleaned["recipient_username"] = (
            parsed.get("recipient_username")
            or recipient_account.user.get_full_name().strip()
            or recipient_account.user.username
        )
        cleaned["recipient_account_name"] = parsed.get("recipient_account_name") or recipient_account.name
        cleaned["note"] = "QR payment"

        if from_account and recipient_account.user_id == from_account.user_id:
            raise ValidationError("Use QR transfer to pay another user.")
        if from_account and amount and from_account.balance < amount:
            raise ValidationError("Insufficient balance in selected account.")
        if from_account and from_account.pin_hash:
            if not account_pin:
                self.add_error("account_pin", "Account PIN is required.")
            elif not from_account.check_pin(account_pin):
                self.add_error("account_pin", "Invalid account PIN.")
        return cleaned


class PaymentRequestForm(forms.Form):
    payer = forms.ModelChoiceField(queryset=User.objects.none())
    recipient_account = forms.ModelChoiceField(queryset=Account.objects.none())
    amount = forms.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0.01"))
    note = forms.CharField(max_length=255, required=False)

    def __init__(self, *args, **kwargs):
        user = kwargs.pop("user")
        super().__init__(*args, **kwargs)
        self.fields["payer"].queryset = User.objects.exclude(pk=user.pk).order_by("username")
        self.fields["recipient_account"].queryset = Account.objects.filter(user=user)


class PaymentRequestApprovalForm(forms.Form):
    from_account = forms.ModelChoiceField(queryset=Account.objects.none())
    account_pin = forms.CharField(max_length=6, required=False, widget=forms.PasswordInput(render_value=False))

    def __init__(self, *args, **kwargs):
        user = kwargs.pop("user")
        request_amount = kwargs.pop("request_amount", None)
        super().__init__(*args, **kwargs)
        self.request_amount = request_amount
        self.fields["from_account"].queryset = Account.objects.filter(user=user)

    def clean(self):
        cleaned = super().clean()
        from_account = cleaned.get("from_account")
        account_pin = (cleaned.get("account_pin") or "").strip()
        if from_account and self.request_amount and from_account.balance < self.request_amount:
            raise ValidationError("Insufficient balance in selected account.")
        if from_account and from_account.pin_hash:
            if not account_pin:
                self.add_error("account_pin", "Account PIN is required.")
            elif not from_account.check_pin(account_pin):
                self.add_error("account_pin", "Invalid account PIN.")
        return cleaned


class BeneficiaryForm(forms.ModelForm):
    class Meta:
        model = Beneficiary
        fields = ["account", "nickname", "is_favorite"]

    def __init__(self, *args, **kwargs):
        user = kwargs.pop("user")
        super().__init__(*args, **kwargs)
        self.fields["account"].queryset = Account.objects.exclude(user=user).select_related("user")

    def clean_account(self):
        account = self.cleaned_data["account"]
        if not account.upi_id and account.type not in {Account.TYPE_BANK, Account.TYPE_UPI, Account.TYPE_CASH, Account.TYPE_CARD}:
            raise ValidationError("Select a valid destination account.")
        return account


class AccountPinForm(forms.Form):
    account_pin = forms.CharField(max_length=6, min_length=4, widget=forms.PasswordInput(render_value=False))


class AccountPinResetForm(forms.Form):
    current_pin = forms.CharField(max_length=6, min_length=4, widget=forms.PasswordInput(render_value=False))
    new_pin = forms.CharField(max_length=6, min_length=4, widget=forms.PasswordInput(render_value=False))
    confirm_new_pin = forms.CharField(max_length=6, min_length=4, widget=forms.PasswordInput(render_value=False))

    def clean(self):
        cleaned = super().clean()
        new_pin = (cleaned.get("new_pin") or "").strip()
        confirm_new_pin = (cleaned.get("confirm_new_pin") or "").strip()
        if not new_pin.isdigit() or len(new_pin) < 4 or len(new_pin) > 6:
            self.add_error("new_pin", "PIN must be 4 to 6 digits.")
        if new_pin != confirm_new_pin:
            self.add_error("confirm_new_pin", "New PIN and confirm PIN must match.")
        return cleaned


class AccountPinForgotForm(forms.Form):
    login_password = forms.CharField(widget=forms.PasswordInput(render_value=False))
    new_pin = forms.CharField(max_length=6, min_length=4, widget=forms.PasswordInput(render_value=False))
    confirm_new_pin = forms.CharField(max_length=6, min_length=4, widget=forms.PasswordInput(render_value=False))

    def clean(self):
        cleaned = super().clean()
        new_pin = (cleaned.get("new_pin") or "").strip()
        confirm_new_pin = (cleaned.get("confirm_new_pin") or "").strip()
        if not new_pin.isdigit() or len(new_pin) < 4 or len(new_pin) > 6:
            self.add_error("new_pin", "PIN must be 4 to 6 digits.")
        if new_pin != confirm_new_pin:
            self.add_error("confirm_new_pin", "New PIN and confirm PIN must match.")
        return cleaned


class AccountDeleteForm(forms.Form):
    account_pin = forms.CharField(max_length=6, required=False, widget=forms.PasswordInput(render_value=False))
    confirm_name = forms.CharField(max_length=100)


class UserForm(forms.ModelForm):
    username = forms.CharField(max_length=150)

    class Meta:
        model = User
        fields = ["username", "first_name", "last_name", "email"]

    def clean_username(self):
        username = (self.cleaned_data.get("username") or "").strip()
        qs = User.objects.exclude(pk=self.instance.pk).filter(username__iexact=username)
        if qs.exists():
            raise ValidationError("This username is already taken.")
        return username


class ProfileForm(forms.ModelForm):
    class Meta:
        model = Profile
        fields = ["avatar", "bio", "transfer_handle", "qr_display_name", "share_avatar_in_qr"]

    def clean_transfer_handle(self):
        handle = (self.cleaned_data.get("transfer_handle") or "").strip().lower()
        if not handle:
            return None
        allowed = set("abcdefghijklmnopqrstuvwxyz0123456789_.-")
        if any(char not in allowed for char in handle):
            raise ValidationError("Transfer handle can use lowercase letters, numbers, dots, dashes, and underscores only.")
        qs = Profile.objects.exclude(pk=self.instance.pk).filter(transfer_handle__iexact=handle)
        if qs.exists():
            raise ValidationError("This transfer handle is already in use.")
        return handle


class BankAccountEditForm(forms.ModelForm):
    class Meta:
        model = Account
        fields = [
            "name",
            "type",
            "balance",
            "bank_name",
            "account_number",
            "ifsc_code",
            "upi_id",
            "phone_number",
            "card_holder_name",
            "card_last4",
            "card_cvv",
            "card_expiry",
        ]

    def clean_balance(self):
        amount = self.cleaned_data["balance"]
        if amount < Decimal("0"):
            raise ValidationError("Balance cannot be negative.")
        return amount


class SavingsJarForm(forms.ModelForm):
    class Meta:
        model = SavingsJar
        fields = ["name", "target_amount", "source_account", "auto_transfer_amount", "auto_transfer_frequency", "next_auto_transfer_on"]
        widgets = {
            "next_auto_transfer_on": forms.DateInput(attrs={"type": "date"}),
        }

    def __init__(self, *args, **kwargs):
        user = kwargs.pop("user")
        super().__init__(*args, **kwargs)
        self.fields["source_account"].queryset = Account.objects.filter(user=user)

    def clean(self):
        cleaned = super().clean()
        amount = cleaned.get("auto_transfer_amount") or Decimal("0")
        frequency = cleaned.get("auto_transfer_frequency")
        date_value = cleaned.get("next_auto_transfer_on")
        source_account = cleaned.get("source_account")
        if amount > 0 and not source_account:
            self.add_error("source_account", "Choose a source account for auto-transfer.")
        if amount > 0 and frequency == SavingsJar.FREQ_NONE:
            self.add_error("auto_transfer_frequency", "Select an auto-transfer frequency.")
        if amount > 0 and not date_value:
            self.add_error("next_auto_transfer_on", "Select the first auto-transfer date.")
        return cleaned


class SavingsJarDepositForm(forms.Form):
    jar = forms.ModelChoiceField(queryset=SavingsJar.objects.none())
    source_account = forms.ModelChoiceField(queryset=Account.objects.none())
    account_pin = forms.CharField(max_length=6, required=False, widget=forms.PasswordInput(render_value=False))
    amount = forms.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0.01"))
    note = forms.CharField(max_length=255, required=False)

    def __init__(self, *args, **kwargs):
        user = kwargs.pop("user")
        super().__init__(*args, **kwargs)
        self.fields["jar"].queryset = SavingsJar.objects.filter(user=user)
        self.fields["source_account"].queryset = Account.objects.filter(user=user)
        self.fields["source_account"].label = "Deduct From Account"
        self.fields["account_pin"].label = "Account PIN"

    def clean_amount(self):
        amount = self.cleaned_data["amount"]
        if amount <= Decimal("0"):
            raise ValidationError("Amount must be greater than zero.")
        return amount

    def clean(self):
        cleaned = super().clean()
        source_account = cleaned.get("source_account")
        amount = cleaned.get("amount")
        account_pin = (cleaned.get("account_pin") or "").strip()
        if source_account and amount and source_account.balance < amount:
            raise ValidationError("Insufficient balance in selected account.")
        if source_account and source_account.pin_hash:
            if not account_pin:
                self.add_error("account_pin", "Account PIN is required.")
            elif not source_account.check_pin(account_pin):
                self.add_error("account_pin", "Invalid account PIN.")
        return cleaned


class SavingsJarWithdrawForm(forms.Form):
    jar = forms.ModelChoiceField(queryset=SavingsJar.objects.none())
    destination_account = forms.ModelChoiceField(queryset=Account.objects.none())
    account_pin = forms.CharField(max_length=6, required=False, widget=forms.PasswordInput(render_value=False))
    amount = forms.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0.01"))
    note = forms.CharField(max_length=255, required=False)

    def __init__(self, *args, **kwargs):
        user = kwargs.pop("user")
        super().__init__(*args, **kwargs)
        self.fields["jar"].queryset = SavingsJar.objects.filter(user=user)
        self.fields["destination_account"].queryset = Account.objects.filter(user=user)
        self.fields["destination_account"].label = "Withdraw To Account"
        self.fields["account_pin"].label = "Account PIN"

    def clean(self):
        cleaned = super().clean()
        destination_account = cleaned.get("destination_account")
        account_pin = (cleaned.get("account_pin") or "").strip()
        if destination_account and destination_account.pin_hash:
            if not account_pin:
                self.add_error("account_pin", "Account PIN is required.")
            elif not destination_account.check_pin(account_pin):
                self.add_error("account_pin", "Invalid account PIN.")
        return cleaned


class LoanRequestForm(forms.Form):
    loan_type = forms.ModelChoiceField(queryset=LoanType.objects.none())
    amount = forms.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("1000.00"))
    term_months = forms.IntegerField(min_value=1, max_value=360)
    start_date = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}), initial=date.today)
    disbursement_account = forms.ModelChoiceField(queryset=Account.objects.none(), required=False)
    disbursement_bank_name = forms.CharField(max_length=120, required=False)
    disbursement_account_number = forms.CharField(max_length=40, required=False)
    disbursement_ifsc_code = forms.CharField(max_length=20, required=False)
    enable_auto_pay = forms.BooleanField(required=False)
    user_inputs_json = forms.CharField(widget=forms.HiddenInput(), required=False)

    def __init__(self, *args, **kwargs):
        user = kwargs.pop("user", None)
        self.require_disbursement_details = kwargs.pop("require_disbursement_details", False)
        super().__init__(*args, **kwargs)
        self.fields["loan_type"].queryset = LoanType.objects.all().order_by("name")
        self.fields["disbursement_account"].queryset = Account.objects.filter(user=user) if user else Account.objects.none()
        self.fields["disbursement_account"].label = "Credit to my Finova account"
        self.fields["disbursement_bank_name"].label = "External bank name"
        self.fields["disbursement_account_number"].label = "External account number"
        self.fields["disbursement_ifsc_code"].label = "External IFSC code"
        self.fields["enable_auto_pay"].label = "Enable monthly EMI autopay"

    def clean(self):
        cleaned = super().clean()
        disbursement_account = cleaned.get("disbursement_account")
        bank_name = (cleaned.get("disbursement_bank_name") or "").strip()
        account_number = (cleaned.get("disbursement_account_number") or "").strip()
        ifsc_code = (cleaned.get("disbursement_ifsc_code") or "").strip()
        if disbursement_account and not (disbursement_account.bank_name or "").strip():
            self.add_error("disbursement_account", "Select a bank-linked account with a bank name.")
        if self.require_disbursement_details and not disbursement_account and not (bank_name and account_number and ifsc_code):
            raise ValidationError("Choose one of your accounts for loan disbursement or enter bank details manually.")
        return cleaned


class LoanPaymentForm(forms.Form):
    loan_id = forms.IntegerField(widget=forms.HiddenInput())
    amount = forms.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0.01"))


class LoanAutopayForm(forms.Form):
    loan_id = forms.IntegerField(widget=forms.HiddenInput())
    source_account = forms.ModelChoiceField(queryset=Account.objects.none(), required=False)
    enable_auto_pay = forms.BooleanField(required=False)

    def __init__(self, *args, **kwargs):
        user = kwargs.pop("user")
        super().__init__(*args, **kwargs)
        self.fields["source_account"].queryset = Account.objects.filter(user=user)
        self.fields["source_account"].label = "Auto-debit account"
        self.fields["enable_auto_pay"].label = "Enable autopay"
