# Income Expense Management System (Django)

A complete Django project inspired by the `Finance_Hub_Project_Zip.zip` layout, including:

- Dashboard
- Statement (filtering, add transaction, CSV export)
- Cards (create, block/unblock, delete)
  - Card creation now supports full card details (number, holder, expiry, CVV)
  - Track per-card income and expenses with card transaction history
- Loans (simulation, amortization schedule, loan request)
- PIX (transfer and key management)
- Cashback (earnings and redemption)
- Profile (view and edit all user details)
  - Supports avatar upload from local file

## How to run

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python manage.py migrate
python manage.py runserver
```

Open: `http://127.0.0.1:8000/`

## Admin (optional)

```bash
python manage.py createsuperuser
```

Then: `http://127.0.0.1:8000/admin/`
