"""Листи покупцеві про його замовлення."""
import logging

from django.conf import settings
from django.core.mail import send_mail
from django.urls import reverse

log = logging.getLogger(__name__)


def ttn_assigned(order_pk):
    """Лист «замовлення передано до Нової пошти»: надсилається, коли продавець вносить ТТН."""
    from .models import Order

    order = Order.objects.filter(pk=order_pk).first()
    if order is None or not order.ttn or not order.email or order.status == Order.Status.CANCELED:
        return
    base = (settings.SITE_URL or "").rstrip("/")
    lines = [
        f"{order.name}, ваше замовлення №{order.pk} передано до Нової пошти.",
        "",
        f"ТТН: {order.ttn}",
        f"Відстежити посилку: {order.tracking_url}",
    ]
    if order.user_id and base:
        lines += ["", f"Статус також видно в особистому кабінеті: {base}{reverse('account_order', args=[order.pk])}"]
    lines += ["", "Дякуємо, що обрали нас!"]
    try:
        send_mail(f"Замовлення №{order.pk} відправлено", "\n".join(lines), settings.DEFAULT_FROM_EMAIL, [order.email])
    except Exception:
        log.warning("Не вдалося надіслати лист про ТТН замовлення %s", order_pk, exc_info=True)
