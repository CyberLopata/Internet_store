"""Відповіді продавця покупцям із Telegram: Reply на сповіщення «Чат №N» → повідомлення в чаті на сайті.

Бот працює через getUpdates (long polling), тож публічна адреса сайту не потрібна.
Відповідати можуть лише чати зі списку TELEGRAM_CHAT_IDS.
"""
import logging
import re

from django.conf import settings

from . import notifications

log = logging.getLogger(__name__)

THREAD_RE = re.compile(r"Чат №(\d+)")
MAX_LEN = 1000  # як у чаті на сайті


def _reply(chat_id, text, reply_to=None, topic=None):
    payload = {"chat_id": chat_id, "text": text}
    if reply_to:
        payload["reply_to_message_id"] = reply_to
    if topic:
        payload["message_thread_id"] = topic
    try:
        notifications._api_call("sendMessage", payload)
    except notifications.TelegramError as e:
        log.warning("Telegram: не вдалося відповісти в чат %s: %s", chat_id, e)


def handle_update(update):
    """Обробляє одне оновлення Bot API. Повертає створене ChatMessage або None."""
    from .models import ChatMessage, ChatThread

    msg = update.get("message") if isinstance(update, dict) else None
    if not msg or not msg.get("text"):
        return None
    chat_id = str((msg.get("chat") or {}).get("id", ""))
    forum = notifications.forum_chat()
    if chat_id not in {str(c) for c in settings.TELEGRAM_CHAT_IDS} | ({forum} if forum else set()):
        return None  # чужим мовчимо
    in_forum = bool(forum) and chat_id == forum
    mid, topic = msg.get("message_id"), msg.get("message_thread_id")
    text = msg["text"].strip()

    thread = None
    if in_forum and topic:
        # у групі з темами відповідь пишуть прямо в темі чату — Reply не потрібен
        thread = ChatThread.objects.filter(telegram_topic_id=topic).first()
        if thread is None:
            return None
    if thread is None:
        original = msg.get("reply_to_message")
        hints = not in_forum  # у групі не засипаємо підказками звичайні розмови
        if not original:
            if hints and not text.startswith("/"):
                _reply(chat_id, "Щоб відповісти покупцеві, натисніть Reply на сповіщення «Чат №…».", mid)
            return None
        match = THREAD_RE.search(original.get("text") or "")
        if not match:
            if hints:
                _reply(chat_id, "Це не сповіщення про чат. Зробіть Reply на повідомлення «Чат №…».", mid)
            return None
        thread = ChatThread.objects.filter(pk=int(match.group(1))).first()
        if thread is None:
            _reply(chat_id, "Цей чат уже не існує.", mid, topic)
            return None
    if len(text) > MAX_LEN:
        _reply(chat_id, f"Занадто довге повідомлення ({len(text)} з {MAX_LEN} символів). Скоротіть.", mid, topic)
        return None
    reply = ChatMessage.objects.create(thread=thread, seller=True, text=text)
    thread.messages.filter(seller=False, read=False).update(read=True)
    thread.save(update_fields=["updated"])
    _confirm(chat_id, mid, topic, thread, in_forum)
    return reply


def _confirm(chat_id, mid, topic, thread, in_forum):
    if in_forum:
        try:  # у темі підтверджуємо реакцією, щоб не додавати повідомлень
            notifications._api_call("setMessageReaction", {
                "chat_id": chat_id, "message_id": mid, "reaction": [{"type": "emoji", "emoji": "👍"}]})
            return
        except notifications.TelegramError:
            pass
    _reply(chat_id, f"✅ Надіслано покупцеві (чат №{thread.pk})", mid, topic)


def poll_once(offset=None, timeout=25):
    """Один цикл getUpdates. Повертає наступний offset."""
    params = {"timeout": timeout, "allowed_updates": ["message"]}
    if offset is not None:
        params["offset"] = offset
    updates = notifications._api_call("getUpdates", params, timeout=timeout + 10) or []
    for update in updates:
        offset = update["update_id"] + 1
        try:
            handle_update(update)
        except Exception:
            log.exception("Telegram: помилка обробки оновлення")
    return offset
