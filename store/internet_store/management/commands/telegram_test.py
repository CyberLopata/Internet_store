from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from internet_store import notifications


class Command(BaseCommand):
    help = "Надсилає тестове повідомлення в усі чати з TELEGRAM_CHAT_IDS і показує результат."

    def handle(self, *args, **opts):
        if not notifications.enabled():
            raise CommandError("Задайте TELEGRAM_BOT_TOKEN і TELEGRAM_CHAT_IDS у .env.")
        failed = 0
        for chat_id in settings.TELEGRAM_CHAT_IDS:
            try:
                notifications._api_call("sendMessage", {
                    "chat_id": chat_id, "text": "✅ Бот магазину підключено. Сюди надходитимуть замовлення, відгуки та повідомлення."})
                self.stdout.write(f"OK  {chat_id}")
            except notifications.TelegramError as e:
                failed += 1
                self.stdout.write(self.style.ERROR(f"ПОМИЛКА  {chat_id}: {e}"))
        if failed:
            raise CommandError(f"Не вдалося надіслати в {failed} чат(и). Бот має отримати від вас /start (або бути доданий у групу).")
