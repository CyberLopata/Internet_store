"""Промокоди: перевірка, розрахунок знижки та збереження застосованого коду в сесії."""
from decimal import ROUND_HALF_UP, Decimal

from django.db.models import Q
from django.utils import timezone

from .models import Order, PromoCode

SESSION_KEY = "promo"
CENT = Decimal("0.01")


class PromoError(Exception):
    """Промокод не можна застосувати; текст призначений для показу покупцеві."""


def _on_sale(product):
    return bool(product.old_price and product.old_price > product.price)


def eligible_total(promo, items):
    """Сума позицій, на які діє знижка."""
    return sum((i["subtotal"] for i in items if not (promo.exclude_sale and _on_sale(i["product"]))), Decimal("0"))


def discount_amount(promo, items):
    base = eligible_total(promo, items)
    if promo.kind == PromoCode.Kind.PERCENT:
        amount = base * promo.value / Decimal("100")
    else:
        amount = promo.value
    return min(amount, base).quantize(CENT, rounding=ROUND_HALF_UP)


def _customer_filter(user, email, phone):
    q = Q()
    if user is not None and getattr(user, "is_authenticated", False):
        q |= Q(user=user)
    if email:
        q |= Q(email__iexact=email.strip())
    digits = "".join(ch for ch in (phone or "") if ch.isdigit())
    if len(digits) >= 9:
        q |= Q(phone__endswith=digits[-9:])
    return q


def validate(promo, items, user=None, email="", phone=""):
    """Повертає суму знижки або кидає PromoError."""
    now = timezone.now()
    if not promo.is_active or (promo.starts_at and promo.starts_at > now) or (promo.ends_at and promo.ends_at < now):
        raise PromoError("Цей промокод недійсний або термін його дії завершився.")
    if promo.max_uses is not None and promo.used_count >= promo.max_uses:
        raise PromoError("Цей промокод уже використано максимальну кількість разів.")
    base = eligible_total(promo, items)
    if base <= 0:
        raise PromoError("Промокод не діє на товари з вашого кошика (він не поширюється на SALE).")
    if base < promo.min_order:
        raise PromoError(f"Промокод діє від {promo.min_order:.0f} ₴ (товари, на які поширюється знижка).")
    if promo.once_per_customer:
        q = _customer_filter(user, email, phone)
        if q and promo.orders.exclude(status=Order.Status.CANCELED).filter(q).exists():
            raise PromoError("Ви вже використовували цей промокод.")
    amount = discount_amount(promo, items)
    if amount <= 0:
        raise PromoError("Промокод не дає знижки на цей кошик.")
    return amount


def find(code):
    return PromoCode.objects.filter(code=PromoCode.normalize(code)).first()


def apply_code(request, code, items):
    """Перевіряє код і запам'ятовує його в сесії. Кидає PromoError."""
    promo = find(code)
    if promo is None:
        raise PromoError("Такого промокоду не існує.")
    validate(promo, items, request.user)
    request.session[SESSION_KEY] = promo.code
    return promo


def remove_code(request):
    request.session.pop(SESSION_KEY, None)


def current(request, items):
    """(промокод, знижка) для кошика; недійсний код мовчки прибирається, пояснення — в error."""
    code = request.session.get(SESSION_KEY)
    if not code or not items:
        return None, Decimal("0"), ""
    promo = find(code)
    try:
        if promo is None:
            raise PromoError("Промокод більше не діє.")
        return promo, validate(promo, items, request.user), ""
    except PromoError as e:
        remove_code(request)
        return None, Decimal("0"), str(e)
