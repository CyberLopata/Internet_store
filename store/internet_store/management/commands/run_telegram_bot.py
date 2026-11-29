import time

from django.conf import settings
from django.core.management.base import BaseCommand

from internet_store import notifications, telegram_bot


class Command(BaseCommand):
    help = "Слухає Telegram-бота: Reply продавця на сповіщення про чат надсилається покупцеві на сайті."

    def handle(self, *args, **options):
        if not notifications.enabled():
            self.stderr.write("Не задано TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_IDS — бот не запущено.")
            return
        # Якщо раніше було налаштовано webhook, getUpdates не працюватиме — прибираємо його.
        try:
            notifications._api_call("deleteWebhook", {})
        except notifications.TelegramError as e:
            self.stderr.write(f"deleteWebhook: {e}")
        self.stdout.write("Бот запущено. Ctrl+C — зупинити.")
        offset = None
        while True:
            try:
                offset = telegram_bot.poll_once(offset)
            except notifications.TelegramError as e:
                self.stderr.write(f"Telegram: {e}; повтор через 5 с")
                time.sleep(5)
            except KeyboardInterrupt:
                break
