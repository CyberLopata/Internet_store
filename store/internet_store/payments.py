"""Онлайн-оплата через LiqPay (платіжна сторінка LiqPay, на якій доступні картки, Google Pay та інші способи).

Потік: замовлення створюється з payment_method=online → покупця відправляють POST-формою (data + signature)
на платіжну сторінку LiqPay → LiqPay викликає server_url (callback) → ТІЛЬКИ тоді, після перевірки підпису,
суми й валюти, замовлення позначається оплаченим. Повернення покупця на result_url нічого не підтверджує.
"""
import base64
import hashlib
import hmac
import json
import logging
import time
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from . import notifications

log = logging.getLogger(__name__)

PAY_URL = "https://www.liqpay.ua/api/3/checkout"
CURRENCY = "UAH"
FAILED_STATUSES = {"failure", "error"}


def enabled():
    return bool(settings.LIQPAY_PUBLIC_KEY and settings.LIQPAY_PRIVATE_KEY)


def sign(data):
    """base64(sha1(private_key + data + private_key)) — схема підпису LiqPay."""
    raw = (settings.LIQPAY_PRIVATE_KEY + data + settings.LIQPAY_PRIVATE_KEY).encode("utf-8")
    return base64.b64encode(hashlib.sha1(raw).digest()).decode("ascii")


def encode(params):
    return base64.b64encode(json.dumps(params).encode("utf-8")).decode("ascii")


def order_reference(order):
    # Для кожної спроби оплати — унікальний order_id: LiqPay не дозволяє повторно використати старий.
    return f"{order.pk}-{int(time.time())}"


def reference_order_pk(reference):
    head = str(reference).split("-", 1)[0]
    return int(head) if head.isdigit() else None


def build_form(order, return_url, service_url):
    """Поля POST-форми для переходу на платіжну сторінку. Повертає список (name, value)."""
    params = {
        "version": 3,
        "public_key": settings.LIQPAY_PUBLIC_KEY,
        "action": "pay",
        "amount": float(order.total),
        "currency": CURRENCY,
        "description": f"Замовлення №{order.pk}",
        "order_id": order_reference(order),
        "result_url": return_url,
        "server_url": service_url,
        "language": "uk",
    }
    if settings.LIQPAY_SANDBOX:
        params["sandbox"] = 1
    if settings.LIQPAY_PAYTYPES:
        params["paytypes"] = settings.LIQPAY_PAYTYPES
    data = encode(params)
    return [("data", data), ("signature", sign(data))]


def verify_callback(request):
    """Перевіряє підпис callback і повертає розкодований payload (dict) або None."""
    data = request.POST.get("data", "")
    signature = request.POST.get("signature", "")
    if not data or not signature or not hmac.compare_digest(sign(data), signature):
        return None
    try:
        payload = json.loads(base64.b64decode(data), parse_float=Decimal)
    except ValueError:
        return None
    return payload if isinstance(payload, dict) else None


def is_paid_status(status):
    # «sandbox» — успішний тестовий платіж; у бойовому режимі його за оплату не вважаємо.
    return status == "success" or (status == "sandbox" and settings.LIQPAY_SANDBOX)


def _record(order, payload, amount):
    """Журнал платежів для адмінки. Однакові повторні callback не дублюються."""
    from .models import Payment

    Payment.objects.get_or_create(
        order=order, reference=str(payload.get("order_id", ""))[:64],
        external_id=str(payload.get("payment_id", ""))[:64], status=str(payload.get("status", ""))[:32],
        defaults={
            "amount": amount.quantize(Decimal("0.01")) if amount is not None and amount.is_finite() else None,
            "currency": str(payload.get("currency", ""))[:3],
            "payload": json.loads(json.dumps(payload, default=str)),
        },
    )


def apply_callback(payload):
    """Застосовує перевірений callback до замовлення. Ідемпотентно. Повертає True, якщо callback прийнято."""
    from .models import Order

    pk = reference_order_pk(payload.get("order_id", ""))
    if pk is None:
        return False
    with transaction.atomic():
        order = Order.objects.select_for_update().filter(pk=pk, payment_method=Order.PaymentMethod.ONLINE).first()
        if order is None:
            return False
        try:
            amount = Decimal(str(payload.get("amount")))
            amount_ok = amount == order.total
        except (InvalidOperation, ValueError):
            amount, amount_ok = None, False
        _record(order, payload, amount)
        if not amount_ok or payload.get("currency") != CURRENCY:
            log.error("LiqPay: сума/валюта не збігаються для замовлення %s: %r", pk, payload)
            return False
        status = payload.get("status")
        if is_paid_status(status):
            if order.payment_status != Order.PaymentStatus.PAID:
                order.payment_status = Order.PaymentStatus.PAID
                order.paid_at = timezone.now()
                order.save(update_fields=["payment_status", "paid_at"])
                transaction.on_commit(lambda: notifications.order_paid(pk))
                if order.status == Order.Status.CANCELED:
                    # Гроші прийшли вже після автоскасування: замовлення не воскрешаємо, потрібне ручне рішення.
                    log.error("LiqPay: замовлення %s оплачене після скасування — потрібне повернення коштів", pk)
        elif status in FAILED_STATUSES:
            if order.payment_status != Order.PaymentStatus.PAID:
                order.payment_status = Order.PaymentStatus.FAILED
                order.save(update_fields=["payment_status"])
        elif status == "reversed":
            log.warning("LiqPay: платіж за замовлення %s повернено (reversed) — перевірте замовлення вручну", pk)
        # інші статуси (processing, wait_*, 3ds_verify ...) — проміжні, нічого не змінюємо
    return True
