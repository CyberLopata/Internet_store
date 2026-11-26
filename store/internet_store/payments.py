"""Онлайн-оплата через WayForPay (платіжна сторінка, на якій доступний Google Pay).

Потік: замовлення створюється з payment_method=online → покупця відправляють POST-формою
на платіжну сторінку WayForPay → WayForPay викликає serviceUrl (callback) → ТІЛЬКИ тоді,
після перевірки підпису й суми, замовлення позначається оплаченим. Повернення покупця
на returnUrl нічого не підтверджує.
"""
import hashlib
import hmac
import json
import logging
import time
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db import transaction
from django.utils import timezone

log = logging.getLogger(__name__)

PAY_URL = "https://secure.wayforpay.com/pay"
CURRENCY = "UAH"


def enabled():
    return bool(settings.WAYFORPAY_MERCHANT_ACCOUNT and settings.WAYFORPAY_SECRET_KEY and settings.WAYFORPAY_DOMAIN)


def sign(values):
    """HMAC_MD5 від значень, з'єднаних через «;» (схема підпису WayForPay)."""
    msg = ";".join(str(v) for v in values).encode("utf-8")
    return hmac.new(settings.WAYFORPAY_SECRET_KEY.encode("utf-8"), msg, hashlib.md5).hexdigest()


def _money(value):
    return f"{Decimal(value):.2f}"


def order_reference(order):
    # Для кожної спроби оплати — унікальний референс: WayForPay не дозволяє повторно використати старий.
    return f"{order.pk}-{int(time.time())}"


def reference_order_pk(reference):
    head = str(reference).split("-", 1)[0]
    return int(head) if head.isdigit() else None


def build_form(order, return_url, service_url):
    """Поля POST-форми для переходу на платіжну сторінку. Повертає список (name, value)."""
    items = list(order.items.all())
    names = [i.full_name for i in items]
    counts = [str(i.quantity) for i in items]
    prices = [_money(i.price) for i in items]
    ref = order_reference(order)
    date = int(order.created.timestamp())
    amount = _money(order.total)
    signature = sign(
        [settings.WAYFORPAY_MERCHANT_ACCOUNT, settings.WAYFORPAY_DOMAIN, ref, date, amount, CURRENCY,
         *names, *counts, *prices]
    )
    fields = [
        ("merchantAccount", settings.WAYFORPAY_MERCHANT_ACCOUNT),
        ("merchantAuthType", "SimpleSignature"),
        ("merchantDomainName", settings.WAYFORPAY_DOMAIN),
        ("merchantSignature", signature),
        ("orderReference", ref),
        ("orderDate", date),
        ("amount", amount),
        ("currency", CURRENCY),
        ("returnUrl", return_url),
        ("serviceUrl", service_url),
        ("language", "UA"),
        ("clientFirstName", order.name),
        ("clientPhone", order.phone),
    ]
    if order.email:
        fields.append(("clientEmail", order.email))
    if settings.WAYFORPAY_PAYMENT_SYSTEMS:
        fields.append(("paymentSystems", settings.WAYFORPAY_PAYMENT_SYSTEMS))
    for n, c, p in zip(names, counts, prices):
        fields += [("productName[]", n), ("productCount[]", c), ("productPrice[]", p)]
    return fields


def parse_callback(request):
    """Тіло callback — JSON. Числа лишаємо рядками «як прийшли»: саме з них WayForPay рахує підпис."""
    body = request.body.decode("utf-8") or "{}"
    try:
        data = json.loads(body, parse_float=str, parse_int=str)
    except ValueError:
        # деякі конфігурації шлють JSON як єдиний ключ form-urlencoded
        keys = list(request.POST.keys())
        try:
            data = json.loads(keys[0], parse_float=str, parse_int=str) if keys else {}
        except ValueError:
            data = {}
    return data if isinstance(data, dict) else {}


def callback_signature_ok(data):
    keys = ("merchantAccount", "orderReference", "amount", "currency", "authCode", "cardPan",
            "transactionStatus", "reasonCode")
    expected = sign([data.get(k, "") for k in keys])
    return hmac.compare_digest(expected, str(data.get("merchantSignature", "")))


def accept_response(reference):
    ts = int(time.time())
    return {"orderReference": reference, "status": "accept", "time": ts, "signature": sign([reference, "accept", ts])}


def apply_callback(data):
    """Застосовує перевірений callback до замовлення. Ідемпотентно. Повертає True, якщо callback прийнято."""
    from .models import Order

    pk = reference_order_pk(data.get("orderReference", ""))
    if pk is None:
        return False
    with transaction.atomic():
        order = Order.objects.select_for_update().filter(pk=pk, payment_method=Order.PaymentMethod.ONLINE).first()
        if order is None:
            return False
        try:
            amount_ok = Decimal(str(data.get("amount"))) == order.total
        except (InvalidOperation, ValueError):
            amount_ok = False
        if not amount_ok or data.get("currency") != CURRENCY:
            log.error("WayForPay: сума/валюта не збігаються для замовлення %s: %r", pk, data)
            return False
        if data.get("transactionStatus") == "Approved":
            if order.payment_status != Order.PaymentStatus.PAID:
                order.payment_status = Order.PaymentStatus.PAID
                order.paid_at = timezone.now()
                order.save(update_fields=["payment_status", "paid_at"])
                if order.status == Order.Status.CANCELED:
                    # Гроші прийшли вже після автоскасування: замовлення не воскрешаємо, потрібне ручне рішення.
                    log.error("WayForPay: замовлення %s оплачене після скасування — потрібне повернення коштів", pk)
        elif order.payment_status != Order.PaymentStatus.PAID:
            order.payment_status = Order.PaymentStatus.FAILED
            order.save(update_fields=["payment_status"])
    return True
