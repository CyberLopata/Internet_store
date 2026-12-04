from . import novaposhta
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import (
    LoginView, PasswordChangeView, PasswordResetCompleteView, PasswordResetConfirmView,
    PasswordResetDoneView, PasswordResetView,
)
from django.contrib.messages.views import SuccessMessageMixin
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse_lazy
from django.views.decorators.http import require_POST
from django.utils.http import url_has_allowed_host_and_scheme

from . import email_verification, novaposhta
from .account_forms import LoginForm, ProfileForm, RegisterForm
from .models import Order, PendingRegistration

AUTH_BACKEND = "internet_store.backends.EmailOrUsernameBackend"


def _safe_next(request):
    """Адреса повернення після входу, лише на цей самий сайт (захист від open redirect)."""
    nxt = request.POST.get("next") or request.GET.get("next") or ""
    if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return nxt
    return ""


PENDING_KEY = "pending_registration"
PENDING_NEXT_KEY = "pending_registration_next"


def register(request):
    if request.user.is_authenticated:
        return redirect("account")
    form = RegisterForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        if form.cleaned_data["website"]:  # спрацювала приманка: вдаємо успіх, але нічого не створюємо
            return redirect("index")
        d = form.cleaned_data
        try:
            pending, note = email_verification.start(d["email"], d["first_name"], d["last_name"], d["patronymic"], d["phone"],
                                                     form.password_hash(),
                                                     pending_pk=request.session.get(PENDING_KEY))
        except email_verification.VerificationError as e:
            form.add_error("email", str(e))
        else:
            request.session[PENDING_KEY] = pending.pk
            request.session[PENDING_NEXT_KEY] = _safe_next(request)
            if note:
                messages.info(request, note)
            else:
                messages.success(request, f"Ми надіслали 6-значний код на {pending.email}.")
            return redirect("register_verify")
    return render(request, "account/register.html", {"form": form, "next": _safe_next(request)})


def _pending(request):
    return PendingRegistration.objects.filter(pk=request.session.get(PENDING_KEY)).first()


def register_verify(request):
    """Крок 2: введення 6-значного коду з листа. Після цього створюється акаунт і покупець входить."""
    if request.user.is_authenticated:
        return redirect("account")
    pending = _pending(request)
    if pending is None:
        messages.info(request, "Почніть реєстрацію спочатку.")
        return redirect("register")
    error = ""
    if request.method == "POST":
        action = request.POST.get("action", "confirm")
        if action == "resend":
            try:
                email_verification.issue_code(pending)
                messages.success(request, "Новий код надіслано.")
            except email_verification.VerificationError as e:
                messages.error(request, str(e))
            return redirect("register_verify")
        try:
            user = email_verification.confirm(pending, request.POST.get("code", ""))
        except email_verification.VerificationError as e:
            error = str(e)
            if not PendingRegistration.objects.filter(pk=pending.pk).exists():  # заявку видалено (email зайнято)
                request.session.pop(PENDING_KEY, None)
                messages.error(request, error)
                return redirect("login")
        else:
            nxt = request.session.pop(PENDING_NEXT_KEY, "")
            request.session.pop(PENDING_KEY, None)
            login(request, user, backend=AUTH_BACKEND)
            messages.success(request, "Email підтверджено. Ласкаво просимо!")
            return redirect(nxt if nxt and url_has_allowed_host_and_scheme(
                nxt, allowed_hosts={request.get_host()}, require_https=request.is_secure()) else "account")
    return render(request, "account/register_verify.html", {"pending": pending, "error": error})


@require_POST
def register_cancel(request):
    """«Змінити email»: забуває заявку в цій сесії й повертає до форми реєстрації.

    Сам запис лишається до кінця доби, щоб ліміт листів на адресу не обнулявся.
    """
    request.session.pop(PENDING_KEY, None)
    return redirect("register")


login_view = LoginView.as_view(
    template_name="account/login.html", authentication_form=LoginForm, redirect_authenticated_user=True)


@login_required
def account(request):
    form = ProfileForm(request.POST or None, user=request.user)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Дані збережено.")
        return redirect("account")
    return render(request, "account/profile.html", {"form": form, "section": "profile", "np_enabled": novaposhta.enabled()})


@login_required
def orders(request):
    return render(request, "account/orders.html", {
        "orders": request.user.orders.prefetch_related("items"), "section": "orders"})


@login_required
def order_detail(request, pk):
    order = get_object_or_404(Order.objects.prefetch_related("items"), pk=pk, user=request.user)  # лише власні
    return render(request, "account/order_detail.html", {
        "order": order, "tracking": novaposhta.tracking_for(order), "section": "orders"})


class PasswordChange(SuccessMessageMixin, PasswordChangeView):
    template_name = "account/password_change.html"
    success_url = reverse_lazy("account")
    success_message = "Пароль змінено."

    def get_context_data(self, **kwargs):
        return super().get_context_data(section="password", **kwargs)


class PasswordReset(PasswordResetView):
    template_name = "account/password_reset.html"
    email_template_name = "account/password_reset_email.txt"
    subject_template_name = "account/password_reset_subject.txt"
    success_url = reverse_lazy("password_reset_done")


class PasswordResetDone(PasswordResetDoneView):
    template_name = "account/password_reset_done.html"


class PasswordResetConfirm(PasswordResetConfirmView):
    template_name = "account/password_reset_confirm.html"
    success_url = reverse_lazy("password_reset_complete")


class PasswordResetComplete(PasswordResetCompleteView):
    template_name = "account/password_reset_complete.html"
