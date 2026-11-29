"""«Повідомити про наявність»: лист покупцям, коли варіант товару знову з'являється на складі."""
import logging
import threading

from django.conf import settings
from django.core import signing
from django.core.mail import send_mail
from django.db import close_old_connections, transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

log = logging.getLogger(__name__)

SALT = "stock-unsubscribe"
MAX_ACTIVE_PER_EMAIL = 20


def token(sub):
    return signing.dumps(sub.pk, salt=SALT)


def sub_from_token(value):
    from .models import StockSubscription

    try:
        pk = signing.loads(value, salt=SALT)
    except signing.BadSignature:
        return None
    return StockSubscription.objects.filter(pk=pk).first()


def _body(sub, variant):
    base = (settings.SITE_URL or "").rstrip("/")
    name = sub.product.name + (f" ({variant.label})" if variant is not None and variant.label else "")
    lines = [f"Гарна новина! «{name}» знову в наявності.", ""]
    if base:
        lines += [f"Переглянути товар: {base}{sub.product.get_absolute_url()}", ""]
    lines += ["Кількість обмежена, тому не зволікайте.", ""]
    if base:
        lines += [f"Більше не отримувати такі листи: {base}{reverse('stock_unsubscribe', args=[token(sub)])}"]
    return name, "\n".join(lines)


def notify(variant_ids):
    """Надсилає листи підписникам цих варіантів. Кожна підписка спрацьовує один раз."""
    from .models import ProductVariant, StockSubscription

    for variant in ProductVariant.objects.filter(pk__in=variant_ids).select_related("product"):
        if not variant.available or not variant.product.is_active:
            continue
        subs = StockSubscription.objects.filter(notified_at__isnull=True).filter(
            Q(variant=variant) | Q(variant__isnull=True, product=variant.product)).select_related("product")
        for sub in subs:
            # «забираємо» підписку атомарно: два паралельні виклики не надішлють два листи
            if not StockSubscription.objects.filter(pk=sub.pk, notified_at__isnull=True).update(notified_at=timezone.now()):
                continue
            name, body = _body(sub, variant)
            try:
                send_mail(f"{name} знову в наявності", body, settings.DEFAULT_FROM_EMAIL, [sub.email])
            except Exception:
                StockSubscription.objects.filter(pk=sub.pk).update(notified_at=None)  # спробуємо при наступному поповненні
                log.warning("Не вдалося надіслати лист про наявність (підписка %s)", sub.pk, exc_info=True)


def _run(variant_ids):
    try:
        notify(variant_ids)
    except Exception:
        log.exception("Помилка розсилки про наявність")
    finally:
        if getattr(settings, "STOCK_NOTIFY_ASYNC", True):
            close_old_connections()


def schedule(variant_ids):
    """Викликається при поповненні складу; розсилка йде після коміту й не затримує збереження в адмінці."""
    def go():
        if getattr(settings, "STOCK_NOTIFY_ASYNC", True):
            threading.Thread(target=_run, args=(list(variant_ids),), daemon=True).start()
        else:
            _run(list(variant_ids))

    transaction.on_commit(go)
