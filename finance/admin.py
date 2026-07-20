from django.contrib import admin

from .models import (
    Account,
    Beneficiary,
    Budget,
    Category,
    Goal,
    Loan,
    LoanEMISchedule,
    LoanPayment,
    LoanType,
    Notification,
    PaymentRequest,
    Profile,
    SavingsJar,
    Transaction,
)


admin.site.site_header = "Finova Administration"
admin.site.site_title = "Finova Admin"
admin.site.index_title = "Operations Console"


@admin.register(Transaction)
class TransactionAdmin(admin.ModelAdmin):
    list_display = ("date", "user", "description", "type", "category", "account", "amount")
    search_fields = ("description", "user__username")
    list_filter = ("type", "category", "account")


@admin.register(Account)
class AccountAdmin(admin.ModelAdmin):
    list_display = ("name", "user", "type", "balance")
    list_filter = ("type",)
    search_fields = ("name", "user__username")


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ("name", "user", "icon", "color")
    search_fields = ("name", "user__username")


@admin.register(Budget)
class BudgetAdmin(admin.ModelAdmin):
    list_display = ("user", "category", "amount", "month", "year")
    list_filter = ("year", "month")


@admin.register(Goal)
class GoalAdmin(admin.ModelAdmin):
    list_display = ("name", "user", "target_amount", "saved_amount", "deadline")
    search_fields = ("name", "user__username")


@admin.register(Profile)
class ProfileAdmin(admin.ModelAdmin):
    list_display = ("user", "transfer_handle", "updated_at")


@admin.register(SavingsJar)
class SavingsJarAdmin(admin.ModelAdmin):
    list_display = ("name", "user", "balance", "target_amount", "auto_transfer_frequency", "next_auto_transfer_on")
    search_fields = ("name", "user__username")


@admin.register(Beneficiary)
class BeneficiaryAdmin(admin.ModelAdmin):
    list_display = ("user", "account", "nickname", "is_favorite", "last_used_at")
    list_filter = ("is_favorite",)
    search_fields = ("user__username", "account__name", "nickname")


@admin.register(PaymentRequest)
class PaymentRequestAdmin(admin.ModelAdmin):
    list_display = ("requester", "payer", "amount", "status", "created_at")
    list_filter = ("status",)
    search_fields = ("requester__username", "payer__username", "note")


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    list_display = ("user", "title", "level", "is_read", "created_at")
    list_filter = ("level", "is_read")
    search_fields = ("user__username", "title", "message")


@admin.register(Loan)
class LoanAdmin(admin.ModelAdmin):
    list_display = ("user", "name", "loan_type", "principal_amount", "eligibility_status", "next_due_date", "status")
    list_filter = ("status",)
    search_fields = ("user__username", "name")


@admin.register(LoanType)
class LoanTypeAdmin(admin.ModelAdmin):
    list_display = ("name", "interest_rate", "min_amount", "max_amount", "created_at")
    search_fields = ("name",)


@admin.register(LoanEMISchedule)
class LoanEMIScheduleAdmin(admin.ModelAdmin):
    list_display = ("loan", "installment_number", "due_date", "emi_amount", "is_paid")
    list_filter = ("is_paid",)


@admin.register(LoanPayment)
class LoanPaymentAdmin(admin.ModelAdmin):
    list_display = ("loan", "amount", "paid_on", "created_at")
