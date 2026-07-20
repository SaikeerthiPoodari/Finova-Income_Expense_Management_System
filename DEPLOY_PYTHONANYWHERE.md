# PythonAnywhere Deployment

## 1. Upload the project

Clone or upload this folder to PythonAnywhere so the app lives at:

```text
/home/<your-username>/IncomeExpense
```

## 2. Create a virtualenv

```bash
mkvirtualenv --python=/usr/bin/python3.12 finova-env
workon finova-env
cd /home/<your-username>/IncomeExpense
pip install -r requirements.txt
```

If Python 3.12 is not available in your account, create the virtualenv with the newest Python version that PythonAnywhere offers and that supports your installed Django version.

## 3. Add environment variables

In a Bash console on PythonAnywhere:

```bash
cp .env.example .env
```

Then edit `.env` and set:

- `SECRET_KEY` to a long random value
- `ALLOWED_HOSTS` to your PythonAnywhere hostname
- `CSRF_TRUSTED_ORIGINS` to `https://<your-username>.pythonanywhere.com`
- `DJANGO_DB_PATH` to a writable path like `/home/<your-username>/IncomeExpense/db.sqlite3`

## 4. Create the web app

In the PythonAnywhere Web tab:

1. Create a new web app.
2. Choose `Manual configuration`.
3. Pick the same Python version used for the virtualenv.

## 5. Configure the WSGI file

Open the WSGI configuration file from the Web tab and replace its contents with:

```python
import os
import sys
from pathlib import Path

project_home = Path("/home/<your-username>/IncomeExpense")
if str(project_home) not in sys.path:
    sys.path.insert(0, str(project_home))

env_path = project_home / ".env"
if env_path.exists():
    for raw_line in env_path.read_text().splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "income_expense_system.settings")

from django.core.wsgi import get_wsgi_application

application = get_wsgi_application()
```

## 6. Point the web app to the virtualenv

In the Web tab, set the virtualenv path to:

```text
/home/<your-username>/.virtualenvs/finova-env
```

## 7. Run Django setup commands

In a Bash console:

```bash
workon finova-env
cd /home/<your-username>/IncomeExpense
python manage.py migrate
python manage.py collectstatic --noinput
python manage.py check --deploy
```

## 8. Configure static and media files

In the Web tab Static files section, add:

- URL: `/static/`
- Directory: `/home/<your-username>/IncomeExpense/staticfiles`

- URL: `/media/`
- Directory: `/home/<your-username>/IncomeExpense/media`

## 9. Reload the site

Press `Reload` in the Web tab.

## 10. Optional first-run tasks

Create an admin user if needed:

```bash
python manage.py createsuperuser
```

Seed sample loan types if your database is empty:

```bash
python manage.py shell -c "from finance.services import seed_default_loan_types; seed_default_loan_types()"
```

## Notes

- This project uses WhiteNoise, so static files are production-ready after `collectstatic`.
- Production security settings automatically turn on when `DJANGO_DEBUG=0`.
- If you later add a custom domain, update both `ALLOWED_HOSTS` and `CSRF_TRUSTED_ORIGINS`.
