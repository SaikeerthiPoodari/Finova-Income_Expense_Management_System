from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.db import migrations, models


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


def create_bank_users(apps, schema_editor):
    User = apps.get_model(*settings.AUTH_USER_MODEL.split("."))
    for bank_name in INDIAN_BANK_NAMES:
        username = "".join(bank_name.lower().split())
        password = f"{username}@123"
        defaults = {
            "first_name": bank_name,
            "last_name": "Bank",
            "email": f"{username}@finova.bank",
            "is_active": True,
            "password": make_password(password),
        }
        user, created = User.objects.get_or_create(username=username, defaults=defaults)
        if not created:
            updated = False
            for field, value in defaults.items():
                if getattr(user, field) != value:
                    setattr(user, field, value)
                    updated = True
            if updated:
                user.save()


class Migration(migrations.Migration):
    dependencies = [
        ("finance", "0011_loantype_loan_approved_at_loan_decision_notes_and_more"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="account",
            name="card_cvv",
            field=models.CharField(blank=True, max_length=4),
        ),
        migrations.AddField(
            model_name="loan",
            name="auto_pay_enabled",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="loan",
            name="disbursement_account",
            field=models.ForeignKey(blank=True, null=True, on_delete=models.deletion.SET_NULL, related_name="loan_disbursements", to="finance.account"),
        ),
        migrations.AddField(
            model_name="loan",
            name="disbursement_account_number",
            field=models.CharField(blank=True, max_length=40),
        ),
        migrations.AddField(
            model_name="loan",
            name="disbursement_bank_name",
            field=models.CharField(blank=True, max_length=120),
        ),
        migrations.AddField(
            model_name="loan",
            name="disbursement_ifsc_code",
            field=models.CharField(blank=True, max_length=20),
        ),
        migrations.RunPython(create_bank_users, migrations.RunPython.noop),
    ]
