from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from finance.services import seed_realistic_demo_data_for_all_users, seed_realistic_demo_data_for_user


class Command(BaseCommand):
    help = "Seed realistic demo finance data (accounts, categories, transactions, budgets, goals)."

    def add_arguments(self, parser):
        parser.add_argument("--username", type=str, help="Seed data for a specific username.")

    def handle(self, *args, **options):
        username = options.get("username")
        if username:
            user = get_user_model().objects.filter(username=username).first()
            if not user:
                raise CommandError(f"User '{username}' not found.")
            seeded = seed_realistic_demo_data_for_user(user)
            if seeded:
                self.stdout.write(self.style.SUCCESS(f"Seeded realistic demo data for '{username}'"))
            else:
                self.stdout.write(self.style.WARNING(f"No seed required for '{username}' (transactions already exist)."))
            return

        seeded_count = seed_realistic_demo_data_for_all_users()
        self.stdout.write(self.style.SUCCESS(f"Seeded realistic demo data for {seeded_count} user(s)."))
