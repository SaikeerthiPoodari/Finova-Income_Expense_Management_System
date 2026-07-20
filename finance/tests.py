import json
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.core import signing
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import Account, Budget, Category, Goal, Loan, LoanPayment, LoanType, Notification, PaymentRequest, Profile, SavingsJar, Transaction
from .services import approve_loan, create_loan_application, seed_default_loan_types


class QRTransferTests(TestCase):
    def setUp(self):
        self.sender = User.objects.create_user(username="sender", password="pass12345")
        self.receiver = User.objects.create_user(username="receiver", password="pass12345")
        self.sender_account = Account.objects.create(
            user=self.sender,
            name="Sender Bank",
            type=Account.TYPE_BANK,
            balance=Decimal("500.00"),
            bank_name="State Bank of India",
            account_number="1234567890",
            ifsc_code="SBIN0001234",
            phone_number="9999999999",
        )
        self.sender_account.set_pin("1234")
        self.sender_account.save(update_fields=["pin_hash"])
        self.receiver_account = Account.objects.create(
            user=self.receiver,
            name="Receiver Bank",
            type=Account.TYPE_BANK,
            balance=Decimal("100.00"),
            bank_name="HDFC Bank",
            account_number="9876543210",
            ifsc_code="HDFC0001234",
            phone_number="8888888888",
        )
        self.client.login(username="sender", password="pass12345")

    def _payload_for(self, account, user_label="receiver", account_label="Receiver Bank"):
        token = signing.dumps({"account_id": account.id}, salt="finova-user-payment-qr")
        return f"finova://pay?token={token}&user={user_label}&account={account_label}"

    def test_qr_payment_transfers_money_between_users(self):
        response = self.client.post(
            reverse("transaction_qr_pay"),
            {
                "qrpay-from_account": self.sender_account.id,
                "qrpay-account_pin": "1234",
                "qrpay-recipient_username": "receiver",
                "qrpay-recipient_account_name": "Receiver Bank",
                "qrpay-amount": "75.00",
                "qrpay-note": "Lunch split",
                "qrpay-qr_payload": self._payload_for(self.receiver_account),
            },
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.sender_account.refresh_from_db()
        self.receiver_account.refresh_from_db()
        self.assertEqual(self.sender_account.balance, Decimal("425.00"))
        self.assertEqual(self.receiver_account.balance, Decimal("175.00"))
        self.assertTrue(
            Transaction.objects.filter(user=self.sender, type=Transaction.TYPE_EXPENSE, amount=Decimal("75.00")).exists()
        )
        self.assertTrue(
            Transaction.objects.filter(user=self.receiver, type=Transaction.TYPE_INCOME, amount=Decimal("75.00")).exists()
        )

    def test_qr_payment_rejects_same_user_transfer(self):
        response = self.client.post(
            reverse("transaction_qr_pay"),
            {
                "qrpay-from_account": self.sender_account.id,
                "qrpay-account_pin": "1234",
                "qrpay-recipient_username": "sender",
                "qrpay-recipient_account_name": "Sender Bank",
                "qrpay-amount": "20.00",
                "qrpay-note": "Invalid",
                "qrpay-qr_payload": self._payload_for(self.sender_account, user_label="sender", account_label="Sender Bank"),
            },
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.sender_account.refresh_from_db()
        self.assertEqual(self.sender_account.balance, Decimal("500.00"))
        self.assertFalse(Transaction.objects.filter(user=self.sender, amount=Decimal("20.00")).exists())


class PaymentRequestTests(TestCase):
    def setUp(self):
        self.requester = User.objects.create_user(username="requester", password="pass12345")
        self.payer = User.objects.create_user(username="payer", password="pass12345")
        self.requester_account = Account.objects.create(
            user=self.requester,
            name="Requester Bank",
            type=Account.TYPE_BANK,
            balance=Decimal("50.00"),
            bank_name="State Bank of India",
            account_number="123",
            ifsc_code="SBIN0000001",
            phone_number="9999999999",
        )
        self.payer_account = Account.objects.create(
            user=self.payer,
            name="Payer Bank",
            type=Account.TYPE_BANK,
            balance=Decimal("250.00"),
            bank_name="HDFC Bank",
            account_number="456",
            ifsc_code="HDFC0000001",
            phone_number="8888888888",
        )
        self.payer_account.set_pin("4321")
        self.payer_account.save(update_fields=["pin_hash"])

    def test_payment_request_can_be_created_and_approved(self):
        self.client.login(username="requester", password="pass12345")
        self.client.post(
            reverse("payment_request_create"),
            {
                "request-payer": self.payer.id,
                "request-recipient_account": self.requester_account.id,
                "request-amount": "40.00",
                "request-note": "Dinner",
            },
            follow=True,
        )
        payment_request = PaymentRequest.objects.get()
        self.assertEqual(payment_request.status, PaymentRequest.STATUS_PENDING)
        self.assertTrue(Notification.objects.filter(user=self.payer, title="Payment requested").exists())

        self.client.logout()
        self.client.login(username="payer", password="pass12345")
        self.client.post(
            reverse("payment_request_decide", args=[payment_request.id, "approve"]),
            {
                f"approve-{payment_request.id}-from_account": self.payer_account.id,
                f"approve-{payment_request.id}-account_pin": "4321",
            },
            follow=True,
        )

        payment_request.refresh_from_db()
        self.requester_account.refresh_from_db()
        self.payer_account.refresh_from_db()
        self.assertEqual(payment_request.status, PaymentRequest.STATUS_APPROVED)
        self.assertEqual(self.payer_account.balance, Decimal("210.00"))
        self.assertEqual(self.requester_account.balance, Decimal("90.00"))


class ProfileAndSavingsTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alpha", password="pass12345")
        self.other = User.objects.create_user(username="beta", password="pass12345")
        Profile.objects.create(user=self.other, transfer_handle="beta.handle")
        self.account = Account.objects.create(
            user=self.user,
            name="Primary",
            type=Account.TYPE_BANK,
            balance=Decimal("300.00"),
            bank_name="State Bank of India",
            account_number="123",
            ifsc_code="SBIN0000001",
            phone_number="9999999999",
        )
        self.account.set_pin("1234")
        self.account.save(update_fields=["pin_hash"])
        self.client.login(username="alpha", password="pass12345")

    def test_profile_transfer_handle_must_be_unique(self):
        response = self.client.post(
            reverse("profile"),
            {
                "username": "alpha",
                "first_name": "",
                "last_name": "",
                "email": "",
                "bio": "",
                "transfer_handle": "beta.handle",
                "qr_display_name": "Alpha",
                "share_avatar_in_qr": "on",
            },
        )
        self.assertContains(response, "already in use")

    def test_profile_page_renders_without_existing_profile_row(self):
        Profile.objects.filter(user=self.user).delete()
        response = self.client.get(reverse("profile"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Profile Settings")

    def test_savings_auto_transfer_runs_when_due(self):
        SavingsJar.objects.create(
            user=self.user,
            name="Emergency Fund",
            target_amount=Decimal("1000.00"),
            source_account=self.account,
            auto_transfer_amount=Decimal("25.00"),
            auto_transfer_frequency=SavingsJar.FREQ_WEEKLY,
            next_auto_transfer_on=timezone.localdate(),
        )
        self.client.get(reverse("savings_jar"))
        self.account.refresh_from_db()
        jar = SavingsJar.objects.get(user=self.user, name="Emergency Fund")
        self.assertEqual(self.account.balance, Decimal("275.00"))
        self.assertEqual(jar.balance, Decimal("25.00"))


class DashboardAndLoanExperienceTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="coach", password="pass12345")
        self.account = Account.objects.create(
            user=self.user,
            name="Salary Account",
            type=Account.TYPE_BANK,
            balance=Decimal("1500.00"),
            bank_name="State Bank of India",
            account_number="111",
            ifsc_code="SBIN0000002",
            phone_number="9999999998",
        )
        Profile.objects.create(user=self.user)
        self.client.login(username="coach", password="pass12345")
        Loan.objects.create(
            user=self.user,
            name="Bike Loan",
            amount=Decimal("1200.00"),
            annual_rate=Decimal("10.00"),
            term_months=12,
            monthly_payment=Decimal("105.50"),
            total_payment=Decimal("1266.00"),
            total_interest=Decimal("66.00"),
            total_paid=Decimal("211.00"),
            next_due_date=timezone.localdate() + timedelta(days=5),
            status=Loan.STATUS_ACTIVE,
        )
        SavingsJar.objects.create(
            user=self.user,
            name="Emergency Fund",
            target_amount=Decimal("500.00"),
            source_account=self.account,
            auto_transfer_amount=Decimal("20.00"),
            auto_transfer_frequency=SavingsJar.FREQ_MONTHLY,
            next_auto_transfer_on=timezone.localdate() + timedelta(days=3),
        )
        Transaction.objects.create(
            user=self.user,
            amount=Decimal("3000.00"),
            type=Transaction.TYPE_INCOME,
            description="Salary",
            account=self.account,
            is_recurring=True,
            recurring_frequency=Transaction.RECUR_MONTHLY,
            date=timezone.localdate(),
        )

    def test_dashboard_shows_coach_and_cashflow_sections(self):
        response = self.client.get(reverse("dashboard"))
        self.assertContains(response, "AI Financial Coach")
        self.assertContains(response, "Cashflow Timeline")

    def test_loans_page_shows_detailed_portfolio(self):
        response = self.client.get(reverse("loans"))
        self.assertContains(response, "Active loans")
        self.assertContains(response, "Estimated payoff")
        self.assertContains(response, "Bike Loan")

    def test_loans_page_shows_confirmation_step_after_calculation(self):
        response = self.client.post(
            reverse("loans"),
            {
                "action": "calculate",
                "loan_type": "",
                "amount": "100000",
                "term_months": "24",
                "start_date": timezone.localdate().isoformat(),
                "user_inputs_json": "{}",
            },
        )
        self.assertContains(response, "Choose a loan type")

    def test_dashboard_runs_loan_autopay_when_due(self):
        seed_default_loan_types()
        self.account.balance = Decimal("5000.00")
        self.account.save(update_fields=["balance"])
        personal = LoanType.objects.get(name="Personal")
        auto_loan = create_loan_application(
            user=self.user,
            loan_type=personal,
            principal_amount=Decimal("10000.00"),
            tenure_months=12,
            user_inputs={"salary": "50000", "employment_type": "Salaried", "credit_score": "720"},
        )
        auto_loan.disbursement_account = self.account
        auto_loan.auto_pay_enabled = True
        auto_loan.start_date = timezone.localdate()
        auto_loan.save(update_fields=["disbursement_account", "auto_pay_enabled", "start_date"])
        approve_loan(auto_loan)

        opening_balance = self.account.balance
        response = self.client.get(reverse("dashboard"))

        self.assertEqual(response.status_code, 200)
        auto_loan.refresh_from_db()
        self.account.refresh_from_db()
        self.assertTrue(LoanPayment.objects.filter(loan=auto_loan).exists())
        self.assertEqual(self.account.balance, opening_balance - auto_loan.monthly_payment)
        self.assertTrue(
            Transaction.objects.filter(
                user=self.user,
                account=self.account,
                description__icontains="Autopay EMI",
            ).exists()
        )
        self.assertTrue(Notification.objects.filter(user=self.user, title="Loan autopay successful").exists())


class LoanApiFlowTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="loanuser", password="pass12345")
        self.client.login(username="loanuser", password="pass12345")

    def test_dynamic_loan_application_and_approval_flow(self):
        loan_types_response = self.client.get(reverse("loan_types_api"))
        self.assertEqual(loan_types_response.status_code, 200)
        personal = next(item for item in loan_types_response.json()["results"] if item["name"] == "Personal")
        self.assertTrue(any(item["name"] == "Gold" for item in loan_types_response.json()["results"]))
        self.assertTrue(any(item["name"] == "Medical" for item in loan_types_response.json()["results"]))

        invalid_response = self.client.post(
            reverse("loans_apply_api"),
            data={
                "loan_type_id": personal["id"],
                "amount": "200000",
                "tenure_months": "24",
                "user_inputs": json.dumps({"salary": "50000", "employment_type": "Salaried"}),
            },
        )
        self.assertEqual(invalid_response.status_code, 400)

        apply_response = self.client.post(
            reverse("loans_apply_api"),
            data={
                "loan_type_id": personal["id"],
                "amount": "200000",
                "tenure_months": "24",
                "user_inputs": json.dumps({"salary": "50000", "employment_type": "Salaried", "credit_score": "720"}),
            },
        )
        self.assertEqual(apply_response.status_code, 201)
        loan_id = apply_response.json()["id"]

        eligibility_response = self.client.post(reverse("loan_check_eligibility_api", args=[loan_id]))
        self.assertEqual(eligibility_response.status_code, 200)
        self.assertEqual(eligibility_response.json()["eligibility_status"], "eligible")

        approve_response = self.client.generic("PUT", reverse("loan_approve_api", args=[loan_id]), content_type="application/json")
        self.assertEqual(approve_response.status_code, 200)
        self.assertEqual(approve_response.json()["status"], "active")

        schedule_response = self.client.get(reverse("loan_schedule_api", args=[loan_id]))
        self.assertEqual(schedule_response.status_code, 200)
        self.assertTrue(len(schedule_response.json()["schedule"]) > 0)

        payment_response = self.client.post(reverse("loan_payment_api"), data={"loan_id": loan_id, "amount": "10000"})
        self.assertEqual(payment_response.status_code, 201)


class LoanGuidedFlowTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="guidedloan", password="pass12345")
        self.client.login(username="guidedloan", password="pass12345")

    def test_calculated_loan_requires_user_confirmation(self):
        loan_types_response = self.client.get(reverse("loan_types_api"))
        personal = next(item for item in loan_types_response.json()["results"] if item["name"] == "Personal")

        response = self.client.post(
            reverse("loans"),
            {
                "action": "calculate",
                "loan_type": personal["id"],
                "amount": "200000",
                "term_months": "24",
                "start_date": timezone.localdate().isoformat(),
                "user_inputs_json": json.dumps(
                    {"salary": "50000", "employment_type": "Salaried", "credit_score": "720"}
                ),
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Do you want to take this loan?")
        self.assertContains(response, "Yes, Take This Loan")
        self.assertEqual(Loan.objects.count(), 0)


class LogoutFlowTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="logoutuser", password="pass12345")
        self.client.login(username="logoutuser", password="pass12345")

    def test_app_logout_redirects_to_auth_gateway_and_clears_session(self):
        response = self.client.get(reverse("app_logout"), follow=True)

        self.assertRedirects(response, reverse("auth_gateway"))
        self.assertFalse("_auth_user_id" in self.client.session)

    def test_accounts_logout_route_uses_safe_logout_flow(self):
        self.client.login(username="logoutuser", password="pass12345")
        response = self.client.get(reverse("logout"), follow=True)

        self.assertRedirects(response, reverse("auth_gateway"))
        self.assertFalse("_auth_user_id" in self.client.session)


class ApplicationSmokeTests(TestCase):
    def setUp(self):
        seed_default_loan_types()
        self.user = User.objects.create_user(username="smokeuser", password="pass12345", first_name="Smoke")
        self.bank_user, _ = User.objects.get_or_create(
            username="statebankofindia",
            defaults={
                "first_name": "State Bank of India",
                "email": "statebankofindia@finova.bank",
            },
        )
        self.bank_user.set_password("statebankofindia@123")
        self.bank_user.email = "statebankofindia@finova.bank"
        self.bank_user.first_name = "State Bank of India"
        self.bank_user.save(update_fields=["password", "email", "first_name"])
        Profile.objects.create(user=self.user, qr_display_name="Smoke User")
        self.account = Account.objects.create(
            user=self.user,
            name="Smoke Account",
            type=Account.TYPE_BANK,
            balance=Decimal("2500.00"),
            bank_name="State Bank of India",
            account_number="111122223333",
            ifsc_code="SBIN0000101",
            phone_number="9999999997",
        )
        self.account.set_pin("1234")
        self.account.save(update_fields=["pin_hash"])
        self.category = Category.objects.create(
            user=self.user,
            name="Groceries",
            icon="fa-basket-shopping",
            color="bg-emerald-500",
        )
        SavingsJar.objects.create(
            user=self.user,
            name="Smoke Jar",
            target_amount=Decimal("500.00"),
            source_account=self.account,
            auto_transfer_amount=Decimal("0.00"),
        )
        loan_type = LoanType.objects.get(name="Personal")
        self.loan = Loan.objects.create(
            user=self.user,
            loan_type=loan_type,
            name="Smoke Loan",
            principal_amount=Decimal("10000.00"),
            interest_rate=Decimal("12.00"),
            user_inputs={"salary": "60000", "employment_type": "Salaried", "credit_score": "720"},
            amount=Decimal("10000.00"),
            annual_rate=Decimal("12.00"),
            term_months=12,
            monthly_payment=Decimal("888.49"),
            total_payment=Decimal("10661.88"),
            total_interest=Decimal("661.88"),
            total_paid=Decimal("888.49"),
            disbursement_account=self.account,
            auto_pay_enabled=True,
            start_date=timezone.localdate(),
            next_due_date=timezone.localdate() + timedelta(days=10),
            status=Loan.STATUS_ACTIVE,
        )

    def test_public_pages_render(self):
        self.assertEqual(self.client.get(reverse("auth_gateway")).status_code, 200)
        self.assertEqual(self.client.get(reverse("login")).status_code, 200)
        self.assertEqual(self.client.get(reverse("accounts_register")).status_code, 200)

    def test_customer_pages_and_supporting_routes_render(self):
        self.client.login(username="smokeuser", password="pass12345")
        page_names = [
            "dashboard",
            "transactions",
            "accounts",
            "my_cards",
            "categories",
            "budgets",
            "savings_jar",
            "loans",
            "autopays",
            "reports",
            "notifications",
            "profile",
            "settings",
            "password_change",
        ]
        for page_name in page_names:
            with self.subTest(page=page_name):
                self.assertEqual(self.client.get(reverse(page_name)).status_code, 200)

        self.assertEqual(self.client.get(reverse("goals")).status_code, 302)
        self.assertEqual(self.client.get(reverse("account_detail", args=[self.account.id])).status_code, 200)
        response = self.client.post(
            reverse("account_check_balance", args=[self.account.id]),
            {"account_pin": "1234"},
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(self.account.id, self.client.session.get("unlocked_account_ids", []))
        self.assertEqual(self.client.get(reverse("export_reports_csv")).status_code, 200)
        self.assertEqual(self.client.get(reverse("export_transactions_csv")).status_code, 200)
        self.assertEqual(self.client.get(reverse("loan_types_api")).status_code, 200)
        self.assertEqual(self.client.get(reverse("loan_type_detail_api", args=[self.loan.loan_type_id])).status_code, 200)
        self.assertEqual(self.client.get(reverse("loan_detail_api", args=[self.loan.id])).status_code, 200)
        self.assertEqual(self.client.get(reverse("user_loans_api", args=[self.user.id])).status_code, 200)
        self.assertEqual(self.client.get(reverse("loan_schedule_api", args=[self.loan.id])).status_code, 200)

    def test_bank_dashboard_pages_render(self):
        self.client.login(username="statebankofindia", password="statebankofindia@123")
        for page_name in ["dashboard", "bank_users", "bank_loans", "notifications", "profile", "settings"]:
            with self.subTest(page=page_name):
                self.assertEqual(self.client.get(reverse(page_name)).status_code, 200)


class LoginFlowTests(TestCase):
    def test_login_does_not_update_last_login(self):
        user = User.objects.create_user(username="loginuser", password="pass12345")
        self.assertIsNone(user.last_login)

        response = self.client.post(
            reverse("login"),
            {"username": "loginuser", "password": "pass12345"},
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        user.refresh_from_db()
        self.assertIsNone(user.last_login)


class BankLoanReviewFlowTests(TestCase):
    def setUp(self):
        seed_default_loan_types()
        self.customer = User.objects.create_user(username="borrower", password="pass12345", email="borrower@example.com")
        self.bank_user, _ = User.objects.get_or_create(
            username="statebankofindia",
            defaults={"first_name": "State Bank of India", "email": "statebankofindia@finova.bank"},
        )
        self.bank_user.set_password("statebankofindia@123")
        self.bank_user.email = "statebankofindia@finova.bank"
        self.bank_user.first_name = "State Bank of India"
        self.bank_user.save(update_fields=["password", "email", "first_name"])
        Profile.objects.create(user=self.customer, transfer_handle="borrower.handle", qr_display_name="Borrower")
        self.account = Account.objects.create(
            user=self.customer,
            name="Borrower Salary Account",
            type=Account.TYPE_BANK,
            balance=Decimal("1500.00"),
            bank_name="State Bank of India",
            account_number="999988887777",
            ifsc_code="SBIN0000202",
            phone_number="9999999996",
        )

    def test_customer_request_is_queued_for_bank_approval(self):
        self.client.login(username="borrower", password="pass12345")
        loan_type = LoanType.objects.get(name="Personal")
        response = self.client.post(
            reverse("loans"),
            {
                "action": "request_loan",
                "loan_type": loan_type.id,
                "amount": "200000",
                "term_months": "24",
                "start_date": timezone.localdate().isoformat(),
                "disbursement_account": self.account.id,
                "disbursement_bank_name": "",
                "disbursement_account_number": "",
                "disbursement_ifsc_code": "",
                "enable_auto_pay": "on",
                "user_inputs_json": json.dumps(
                    {"salary": "50000", "employment_type": "Salaried", "credit_score": "720"}
                ),
            },
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        loan = Loan.objects.get(user=self.customer)
        self.assertEqual(loan.status, Loan.STATUS_PENDING)
        self.assertTrue(Notification.objects.filter(user=self.bank_user, title="New loan application").exists())

        self.client.logout()
        self.client.login(username="statebankofindia", password="statebankofindia@123")
        bank_page = self.client.get(reverse("bank_loans"))
        self.assertContains(bank_page, "Borrower")
        self.assertContains(bank_page, "Personal Loan")
        self.assertContains(bank_page, "borrower@example.com")

    def test_bank_can_approve_pending_loan_request(self):
        loan_type = LoanType.objects.get(name="Personal")
        loan = create_loan_application(
            user=self.customer,
            loan_type=loan_type,
            principal_amount=Decimal("100000.00"),
            tenure_months=24,
            user_inputs={"salary": "50000", "employment_type": "Salaried", "credit_score": "720"},
        )
        loan.disbursement_account = self.account
        loan.auto_pay_enabled = True
        loan.save(update_fields=["disbursement_account", "auto_pay_enabled"])

        opening_balance = self.account.balance
        self.client.login(username="statebankofindia", password="statebankofindia@123")
        response = self.client.post(
            reverse("bank_loans"),
            {"action": "approve_loan", "loan_id": loan.id},
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        loan.refresh_from_db()
        self.account.refresh_from_db()
        self.assertEqual(loan.status, Loan.STATUS_ACTIVE)
        self.assertEqual(self.account.balance, opening_balance + loan.amount)
        self.assertTrue(Notification.objects.filter(user=self.customer, title="Loan approved").exists())


class BankCustomerManagementTests(TestCase):
    def setUp(self):
        self.customer = User.objects.create_user(
            username="manageduser",
            password="pass12345",
            first_name="Managed",
            last_name="Customer",
            email="managed@example.com",
        )
        self.bank_user, _ = User.objects.get_or_create(
            username="statebankofindia",
            defaults={"first_name": "State Bank of India", "email": "statebankofindia@finova.bank"},
        )
        self.bank_user.set_password("statebankofindia@123")
        self.bank_user.email = "statebankofindia@finova.bank"
        self.bank_user.first_name = "State Bank of India"
        self.bank_user.save(update_fields=["password", "email", "first_name"])
        self.profile = Profile.objects.create(user=self.customer, transfer_handle="managed.handle", qr_display_name="Managed")
        self.account = Account.objects.create(
            user=self.customer,
            name="Managed Account",
            type=Account.TYPE_BANK,
            balance=Decimal("1200.00"),
            bank_name="State Bank of India",
            account_number="123123123123",
            ifsc_code="SBIN0000303",
            phone_number="9999999995",
        )

    def test_bank_can_view_customer_management_page(self):
        self.client.login(username="statebankofindia", password="statebankofindia@123")
        response = self.client.get(reverse("bank_users"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "manageduser")
        self.assertContains(response, "Managed Customer")

    def test_bank_can_edit_customer_profile_and_account(self):
        self.client.login(username="statebankofindia", password="statebankofindia@123")
        response = self.client.post(
            reverse("bank_users") + f"?user={self.customer.id}&account={self.account.id}",
            {
                "action": "update_customer_profile",
                "username": "manageduser",
                "first_name": "Updated",
                "last_name": "Customer",
                "email": "updated@example.com",
                "bio": "Updated by bank",
                "transfer_handle": "updated.handle",
                "qr_display_name": "Updated Customer",
                "share_avatar_in_qr": "on",
            },
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.customer.refresh_from_db()
        self.profile.refresh_from_db()
        self.assertEqual(self.customer.first_name, "Updated")
        self.assertEqual(self.customer.email, "updated@example.com")
        self.assertEqual(self.profile.transfer_handle, "updated.handle")

        response = self.client.post(
            reverse("bank_users") + f"?user={self.customer.id}&account={self.account.id}",
            {
                "action": "update_customer_account",
                "name": "Managed Premium Account",
                "type": Account.TYPE_BANK,
                "balance": "1800.00",
                "bank_name": "State Bank of India",
                "account_number": "123123123123",
                "ifsc_code": "SBIN0000303",
                "upi_id": "",
                "phone_number": "9999999994",
                "card_holder_name": "",
                "card_last4": "",
                "card_cvv": "",
                "card_expiry": "",
            },
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.account.refresh_from_db()
        self.assertEqual(self.account.name, "Managed Premium Account")
        self.assertEqual(self.account.balance, Decimal("1800.00"))

    def test_bank_can_delete_customer(self):
        self.client.login(username="statebankofindia", password="statebankofindia@123")
        response = self.client.post(
            reverse("bank_users") + f"?user={self.customer.id}&account={self.account.id}",
            {"action": "delete_customer", "confirm_username": "manageduser"},
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(User.objects.filter(username="manageduser").exists())


class BankProfilePageTests(TestCase):
    def setUp(self):
        self.bank_user, _ = User.objects.get_or_create(
            username="statebankofindia",
            defaults={"first_name": "State Bank of India", "email": "statebankofindia@finova.bank"},
        )
        self.bank_user.set_password("statebankofindia@123")
        self.bank_user.email = "statebankofindia@finova.bank"
        self.bank_user.first_name = "State Bank of India"
        self.bank_user.save(update_fields=["password", "email", "first_name"])

    def test_bank_profile_page_renders_bank_specific_content(self):
        self.client.login(username="statebankofindia", password="statebankofindia@123")
        response = self.client.get(reverse("profile"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Bank Profile Settings")
        self.assertContains(response, "Bank Operations Snapshot")


class NewUserDashboardTests(TestCase):
    def test_new_user_dashboard_does_not_seed_demo_financial_data(self):
        user = User.objects.create_user(username="freshuser", password="pass12345")
        self.client.login(username="freshuser", password="pass12345")

        response = self.client.get(reverse("dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Transaction.objects.filter(user=user).count(), 0)
        self.assertEqual(Budget.objects.filter(user=user).count(), 0)
        self.assertEqual(Goal.objects.filter(user=user).count(), 0)
        self.assertEqual(Account.objects.filter(user=user).count(), 1)
        self.assertEqual(Account.objects.get(user=user).balance, Decimal("0.00"))
