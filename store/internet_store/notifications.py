"""Сповіщення продавцю в Telegram: нове замовлення, оплата, скасування, відгук, повідомлення в чаті.

Працює через Bot API (звичайний HTTPS-запит, без сторонніх бібліотек). Сповіщення ніколи не ламають
запит покупця: відправка йде у фоновому потоці з таймаутом, а будь-яка помилка лише логується.
Без TELEGRAM_BOT_TOKEN і TELEGRAM_CHAT_IDS усе це вимкнено.
"""
import functools
import html
import json
import logging
import re
import threading
import urllib.error
import urllib.request

from django.conf import settings
from django.db import transaction
from django.db.models.signals import post_save
from django.urls import reverse

log = logging.getLogger(__name__)

API_URL = "https://api.telegram.org/bot{token}/{method}"
MAX_LEN = 4096
TIMEOUT = 5


class TelegramError(Exception):
    pass


def forum_chat():
    return str(getattr(settings, "TELEGRAM_FORUM_CHAT_ID", "") or "")


def recipients():
    """Куди слати сповіщення: група з темами, якщо вона задана, інакше особисті чати."""
    return [forum_chat()] if forum_chat() else list(settings.TELEGRAM_CHAT_IDS)


def enabled():
    return bool(settings.TELEGRAM_BOT_TOKEN and recipients())


def _api_call(method, payload, token=None, timeout=TIMEOUT):
    """Виклик Bot API. Помилки перетворюються на TelegramError без токена в тексті (він є в URL)."""
    url = API_URL.format(token=token or settings.TELEGRAM_BOT_TOKEN, method=method)
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read())
    except urllib.error.HTTPError as e:
        try:
            desc = json.loads(e.read()).get("description", "")
        except Exception:
            desc = ""
        raise TelegramError(f"HTTP {e.code} {desc}".strip()) from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise TelegramError(type(e).__name__) from None
    if not data.get("ok"):
        raise TelegramError(data.get("description", "невідома помилка"))
    return data.get("result")


def _deliver(text):
    payload = {"text": text, "parse_mode": "HTML", "disable_web_page_preview": True}
    if len(text) > MAX_LEN:  # запас на випадок дуже довгого вмісту: надсилаємо простим текстом
        payload = {"text": html.unescape(re.sub(r"<[^>]+>", "", text))[:MAX_LEN]}
    for chat_id in recipients():
        try:
            _api_call("sendMessage", {**payload, "chat_id": chat_id})
        except TelegramError as e:
            log.warning("Telegram: не вдалося надіслати в чат %s: %s", chat_id, e)
        except Exception as e:  # не показуємо деталі: у них може бути URL з токеном
            log.warning("Telegram: несподівана помилка (%s)", type(e).__name__)


def send(text):
    if not enabled():
        return
    if getattr(settings, "TELEGRAM_ASYNC", True):
        threading.Thread(target=_deliver, args=(text,), daemon=True).start()
    else:
        _deliver(text)


def _safe(fn):
    """Подія сповіщення не має права зламати запит (її часто викликає on_commit)."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception:
            log.exception("Telegram: помилка підготовки сповіщення %s", fn.__name__)
    return wrapper


# ───────────────────────── форматування ─────────────────────────

def _e(value, limit=None):
    value = str(value or "")
    if limit and len(value) > limit:
        value = value[:limit - 1] + "…"
    return html.escape(value)


def _money(value):
    return f"{value:,.0f}".replace(",", " ") + " ₴"


def _link(path, label="Відкрити в адмінці"):
    base = (settings.SITE_URL or "").rstrip("/")
    return f'\n🔗 <a href="{base}{path}">{label}</a>' if base else ""


def _admin_order_link(pk):
    return _link(reverse("admin:internet_store_order_change", args=[pk]))


# ───────────────────────── події ─────────────────────────

@_safe
def order_created(pk):
    from .models import Order

    order = Order.objects.prefetch_related("items").filter(pk=pk).first()
    if order is None:
        return
    items = list(order.items.all())
    lines = [f"• {_e(i.full_name, 80)} × {i.quantity} — {_money(i.subtotal)}" for i in items[:20]]
    if len(items) > 20:
        lines.append(f"… і ще {len(items) - 20}")
    online = order.payment_method == Order.PaymentMethod.ONLINE
    text = (
        f"🛒 <b>Нове замовлення №{order.pk}</b>\n"
        f"👤 {_e(order.name, 120)} · {_e(order.phone, 40)}\n"
        f"📍 {_e(order.city, 100)}, {_e(order.address, 200)}\n"
        f"💳 {'Онлайн, очікує оплати' if online else 'Оплата при отриманні'}\n"
        + "\n".join(lines)
        + (f"\n🏷 Промокод {_e(order.promo_code, 40)}: −{_money(order.discount)}" if order.discount else "")
        + f"\n<b>Разом: {_money(order.total)}</b>"
    )
    if order.comment:
        text += f"\n💬 {_e(order.comment, 400)}"
    send(text + _admin_order_link(order.pk))


@_safe
def order_paid(pk):
    from .models import Order

    order = Order.objects.filter(pk=pk).first()
    if order is None:
        return
    send(f"✅ <b>Замовлення №{order.pk} оплачено</b> — {_money(order.total)}\n"
         f"👤 {_e(order.name, 120)} · {_e(order.phone, 40)}" + _admin_order_link(order.pk))


@_safe
def order_cancelled_by_customer(pk):
    from .models import Order

    order = Order.objects.filter(pk=pk).first()
    if order is None:
        return
    send(f"❌ <b>Покупець скасував замовлення №{order.pk}</b> — {_money(order.total)}\n"
         f"👤 {_e(order.name, 120)} · {_e(order.phone, 40)}\nТовар повернуто на склад." + _admin_order_link(order.pk))


@_safe
def review_created(pk):
    from .models import Review

    review = Review.objects.select_related("product").filter(pk=pk).first()
    if review is None:
        return
    photos = review.photos.count()
    text = (
        f"⭐ <b>Новий відгук {review.rating}/5</b> на «{_e(review.product.name, 120)}»\n"
        f"👤 {_e(review.name, 120)}\n{_e(review.text, 600)}"
    )
    if photos:
        text += f"\n📷 Фото: {photos} (показуються після вашого схвалення)"
    if not review.is_published:
        text += "\n👁 Відгук прихований, поки ви його не опублікуєте."
    send(text + _link(reverse("admin:internet_store_review_change", args=[review.pk])))


def _chat_text(msg):
    text = f"💬 <b>Чат №{msg.thread_id}</b> · {_e(msg.thread.customer_name, 120)}"
    if msg.product:
        text += f"\nПро товар: «{_e(msg.product.name, 120)}»"
    return text + f"\n{_e(msg.text, 800)}"


def _ensure_topic(thread_pk, chat_id, force=False):
    """Повертає id теми цього чату; створює її при потребі (або заново, якщо стару видалили)."""
    from django.db import transaction as tx

    from .models import ChatThread

    with tx.atomic():
        thread = ChatThread.objects.select_for_update().get(pk=thread_pk)
        if thread.telegram_topic_id and not force:
            return thread.telegram_topic_id
        name = f"Чат №{thread.pk} · {thread.customer_name}"[:128]
        topic = _api_call("createForumTopic", {"chat_id": chat_id, "name": name})
        thread.telegram_topic_id = topic["message_thread_id"]
        thread.save(update_fields=["telegram_topic_id"])
        return thread.telegram_topic_id


def _chat_to_topic(pk, close_db=False):
    from django.db import connection

    from .models import ChatMessage

    try:
        msg = ChatMessage.objects.select_related("thread", "product").filter(pk=pk).first()
        if msg is None:
            return
        chat_id = forum_chat()
        text = _chat_text(msg) + _link(reverse("seller_chat_thread", args=[msg.thread_id]), "Відкрити чат на сайті")
        for attempt in (1, 2):
            topic_id = _ensure_topic(msg.thread_id, chat_id, force=attempt == 2)
            try:
                _api_call("sendMessage", {"chat_id": chat_id, "message_thread_id": topic_id, "text": text[:MAX_LEN],
                                          "parse_mode": "HTML", "disable_web_page_preview": True})
                return
            except TelegramError as e:
                if attempt == 1 and "thread not found" in str(e).lower():
                    continue  # тему видалили в Telegram — створюємо нову
                raise
    except TelegramError as e:
        log.warning("Telegram: не вдалося надіслати в тему: %s", e)
    except Exception as e:
        log.warning("Telegram: несподівана помилка (%s)", type(e).__name__)
    finally:
        if close_db:
            connection.close()


@_safe
def chat_message(pk):
    from .models import ChatMessage

    if forum_chat():
        # створення теми — мережевий виклик, тому не затримуємо запит покупця
        if getattr(settings, "TELEGRAM_ASYNC", True):
            threading.Thread(target=_chat_to_topic, args=(pk, True), daemon=True).start()
        else:
            _chat_to_topic(pk)
        return
    msg = ChatMessage.objects.select_related("thread", "product").filter(pk=pk).first()
    if msg is None:
        return
    send(_chat_text(msg) + "\n\n↩️ Натисніть Reply, щоб відповісти покупцеві" +
         _link(reverse("seller_chat_thread", args=[msg.thread_id]), "Відкрити чат на сайті"))


# ───────────────────────── сигнали (відгуки та чат) ─────────────────────────

def _on_review_saved(sender, instance, created, **kwargs):
    if created and enabled():
        transaction.on_commit(lambda: review_created(instance.pk))  # на коміті вже є й фото відгуку


def _on_chat_message_saved(sender, instance, created, **kwargs):
    if not created or instance.seller or not enabled():
        return
    # як і лист продавцю: сповіщаємо лише про перше непрочитане, щоб серія повідомлень не засипала чат.
    # У групі з темами кожен чат має свою тему, тож там надсилаємо всі повідомлення.
    if not forum_chat() and sender.objects.filter(thread_id=instance.thread_id, seller=False, read=False).exclude(pk=instance.pk).exists():
        return
    transaction.on_commit(lambda: chat_message(instance.pk))


def connect():
    from .models import ChatMessage, Review

    post_save.connect(_on_review_saved, sender=Review, dispatch_uid="tg_review")
    post_save.connect(_on_chat_message_saved, sender=ChatMessage, dispatch_uid="tg_chat")
