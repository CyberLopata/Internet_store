from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from internet_store import notifications


class Command(BaseCommand):
    help = "Надсилає тестове повідомлення в усі чати з TELEGRAM_CHAT_IDS (або в групу TELEGRAM_FORUM_CHAT_ID) і показує результат."

    def handle(self, *args, **opts):
        if not notifications.enabled():
            raise CommandError("Задайте TELEGRAM_BOT_TOKEN і TELEGRAM_CHAT_IDS (або TELEGRAM_FORUM_CHAT_ID) у .env.")
        failed = 0
        self.check_forum()
        for chat_id in notifications.recipients():
            try:
                notifications._api_call("sendMessage", {
                    "chat_id": chat_id, "text": "✅ Бот магазину підключено. Сюди надходитимуть замовлення, відгуки та повідомлення."})
                self.stdout.write(f"OK  {chat_id}")
            except notifications.TelegramError as e:
                failed += 1
                self.stdout.write(self.style.ERROR(f"ПОМИЛКА  {chat_id}: {e}"))
        if failed:
            raise CommandError(f"Не вдалося надіслати в {failed} чат(и). Бот має отримати від вас /start (або бути доданий у групу).")

    def check_forum(self):
        """Перевіряє, що група має увімкнені теми, а бот — права керувати ними."""
        chat_id = notifications.forum_chat()
        if not chat_id:
            return
        try:
            chat = notifications._api_call("getChat", {"chat_id": chat_id})
            me = notifications._api_call("getMe", {})
            member = notifications._api_call("getChatMember", {"chat_id": chat_id, "user_id": me["id"]})
        except notifications.TelegramError as e:
            raise CommandError(f"Група {chat_id} недоступна: {e}. Додайте бота в групу.")
        if not chat.get("is_forum"):
            self.stdout.write(self.style.ERROR("У групі не ввімкнено «Теми» (налаштування групи → Теми)."))
        if member.get("status") != "administrator" or not member.get("can_manage_topics"):
            self.stdout.write(self.style.ERROR("Зробіть бота адміністратором групи з правом «Керування темами»."))
