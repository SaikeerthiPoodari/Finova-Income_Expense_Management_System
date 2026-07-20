from .models import Notification


def _is_bank_user(user):
    return bool(getattr(user, "is_authenticated", False) and getattr(user, "email", "").endswith("@finova.bank"))


def app_shell_context(request):
    if not request.user.is_authenticated:
        return {"is_bank_user": False, "bank_display_name": ""}
    return {
        "is_bank_user": _is_bank_user(request.user),
        "bank_display_name": request.user.first_name or request.user.username.replace("_", " ").title(),
    }


def notification_context(request):
    if not request.user.is_authenticated:
        return {"nav_notifications": [], "nav_unread_notifications": 0}

    notifications = Notification.objects.filter(user=request.user).order_by("-created_at")
    return {
        "nav_notifications": notifications[:5],
        "nav_unread_notifications": notifications.filter(is_read=False).count(),
    }
