from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from internet_store import notifications


class Command(BaseCommand):
    help = "Показує chat_id чатів, які писали боту (спершу напишіть боту /start у Telegram)."

    def handle(self, *args, **opts):
        if not settings.TELEGRAM_BOT_TOKEN:
            raise CommandError("Задайте TELEGRAM_BOT_TOKEN у .env (токен видає @BotFather).")
        try:
            updates = notifications._api_call("getUpdates", {"timeout": 0}) or []
        except notifications.TelegramError as e:
            raise CommandError(f"Telegram відповів помилкою: {e}")
        chats = {}
        for u in updates:
            chat = (u.get("message") or u.get("edited_message") or u.get("channel_post") or {}).get("chat")
            if chat:
                chats[chat["id"]] = chat
        if not chats:
            self.stdout.write("Чатів не знайдено. Відкрийте бота в Telegram, натисніть Start (/start) і повторіть команду.")
            return
        for cid, chat in chats.items():
            name = chat.get("title") or " ".join(filter(None, [chat.get("first_name"), chat.get("last_name")])) \
                or chat.get("username", "")
            self.stdout.write(f"{cid}\t{chat.get('type', '')}\t{name}")
        self.stdout.write("\nДодайте потрібний id у .env: TELEGRAM_CHAT_IDS=<id> (кілька — через кому), або id групи з темами: TELEGRAM_FORUM_CHAT_ID=<id>.")
