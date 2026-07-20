FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Build-time secret to allow collectstatic without a real prod key.
ENV SECRET_KEY=build-time-secret
ENV DJANGO_DEBUG=0

RUN python manage.py collectstatic --noinput

CMD ["gunicorn", "income_expense_system.wsgi:application", "--bind", "0.0.0.0:8080"]
