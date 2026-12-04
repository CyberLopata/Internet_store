"""Реєстрація за email із 6-значним кодом підтвердження.

Акаунт створюється лише після введення правильного коду, тож випадкова чи чужа адреса не потрапить у базу.
Код зберігається тільки у вигляді хеша, діє 15 хвилин, після 5 помилок анулюється.

Кожна заявка належить сесії, яка її створила: чужа спроба з тим самим email не змінює її пароль.
Ліміти листів рахуються за адресою (по всіх заявках за добу), тому «почати спочатку» їх не обнуляє.
"""
import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.db.models import F, Max, Sum
from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from .models import PendingRegistration, get_profile

CODE_TTL = timedelta(minutes=15)
RESEND_COOLDOWN = timedelta(seconds=60)
MAX_ATTEMPTS = 5
MAX_SENDS = 5
STALE_AFTER = timedelta(days=1)

User = get_user_model()


class VerificationError(Exception):
    """Помилка підтвердження; текст призначений для показу покупцеві."""


def _hash(pending_pk, code):
    return salted_hmac("email-verification", f"{pending_pk}:{code}").hexdigest()


def _new_code():
    return f"{secrets.randbelow(1_000_000):06d}"


def _send(pending, code):
    body = render_to_string("account/verify_email.txt", {
        "code": code, "name": pending.first_name, "minutes": int(CODE_TTL.total_seconds() // 60)})
    send_mail(f"Код підтвердження: {code}", body, settings.DEFAULT_FROM_EMAIL, [pending.email])


def issue_code(pending):
    """Генерує новий код, зберігає його хеш і надсилає лист. Кидає VerificationError, якщо ліміт вичерпано."""
    now = timezone.now()
    sent = PendingRegistration.objects.filter(email=pending.email, created__gte=now - STALE_AFTER).aggregate(
        total=Sum("sends"), last=Max("sent_at"))
    if sent["last"] and now - sent["last"] < RESEND_COOLDOWN:
        wait = int((RESEND_COOLDOWN - (now - sent["last"])).total_seconds()) + 1
        raise VerificationError(f"Новий код можна запросити через {wait} с.")
    if (sent["total"] or 0) >= MAX_SENDS:
        raise VerificationError("Забагато запитів коду на цю адресу. Спробуйте завтра.")
    code = _new_code()
    pending.code_hash = _hash(pending.pk, code)
    pending.attempts = 0
    pending.sends += 1
    pending.sent_at = now
    pending.save(update_fields=["code_hash", "attempts", "sends", "sent_at"])
    try:
        _send(pending, code)
    except Exception:
        raise VerificationError("Не вдалося надіслати лист. Перевірте адресу й спробуйте ще раз.") from None


def start(email, first_name, last_name, patronymic, phone, password_hash, pending_pk=None):
    """Починає реєстрацію: зберігає заявку й надсилає код.

    pending_pk — заявка з поточної сесії: оновити можна лише її (і лише для того самого email).
    """
    PendingRegistration.objects.filter(created__lt=timezone.now() - STALE_AFTER).delete()
    data = {"first_name": first_name, "last_name": last_name, "patronymic": patronymic,
            "phone": phone, "password_hash": password_hash}
    pending = PendingRegistration.objects.filter(pk=pending_pk, email=email).first() if pending_pk else None
    created = pending is None
    if created:
        pending = PendingRegistration.objects.create(email=email, **data)
    else:
        for field, value in data.items():
            setattr(pending, field, value)
        pending.save(update_fields=list(data))
    try:
        issue_code(pending)
    except VerificationError as e:
        if created or not pending.code_hash:
            pending.delete()
            raise
        # код для цієї адреси щойно надсилали — не спамимо, користувач введе той, що вже є
        return pending, str(e)
    return pending, ""


def confirm(pending, code):
    """Перевіряє код і створює акаунт. Повертає користувача або кидає VerificationError."""
    code = "".join(ch for ch in str(code or "") if ch.isdigit())
    now = timezone.now()
    if not pending.code_hash or now - pending.sent_at > CODE_TTL:
        raise VerificationError("Термін дії коду минув. Надішліть новий код.")
    # спробу «займаємо» атомарно: паралельні запити не обійдуть ліміт
    row = PendingRegistration.objects.filter(pk=pending.pk)
    if not row.filter(attempts__lt=MAX_ATTEMPTS).update(attempts=F("attempts") + 1):
        raise VerificationError("Забагато невдалих спроб. Надішліть новий код.")
    if len(code) != 6 or not constant_time_compare(_hash(pending.pk, code), pending.code_hash):
        pending.refresh_from_db(fields=["attempts"])
        left = max(MAX_ATTEMPTS - pending.attempts, 0)
        raise VerificationError("Невірний код." + (f" Залишилось спроб: {left}." if left else " Надішліть новий код."))
    try:
        with transaction.atomic():
            if User.objects.filter(username__iexact=pending.email).exists() or \
                    User.objects.filter(email__iexact=pending.email).exists():
                pending.delete()
                raise VerificationError("Акаунт з таким email уже існує. Спробуйте увійти.")
            user = User(username=pending.email, email=pending.email, first_name=pending.first_name,
                        last_name=pending.last_name, password=pending.password_hash)
            user.save()
            PendingRegistration.objects.filter(email=pending.email).exclude(pk=pending.pk).delete()
            if pending.phone or pending.patronymic:
                profile = get_profile(user)
                profile.phone, profile.patronymic = pending.phone, pending.patronymic
                profile.save(update_fields=["phone", "patronymic"])
            pending.delete()
    except IntegrityError:
        raise VerificationError("Акаунт з таким email уже існує. Спробуйте увійти.") from None
    return user
