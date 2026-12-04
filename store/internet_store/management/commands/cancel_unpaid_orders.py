from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from internet_store.models import Order


class Command(BaseCommand):
    help = "Скасовує неоплачені онлайн-замовлення старші за таймаут і повертає товар на склад (запускати з cron)."

    def add_arguments(self, parser):
        parser.add_argument("--minutes", type=int, default=settings.UNPAID_ORDER_TIMEOUT_MINUTES)

    def handle(self, *args, **opts):
        cutoff = timezone.now() - timedelta(minutes=opts["minutes"])
        qs = Order.objects.filter(
            payment_method=Order.PaymentMethod.ONLINE, status=Order.Status.NEW, created__lt=cutoff,
            payment_status__in=[Order.PaymentStatus.UNPAID, Order.PaymentStatus.PENDING, Order.PaymentStatus.FAILED],
        )
        n = 0
        for pk in list(qs.values_list("pk", flat=True)):
            with transaction.atomic():
                # блокуємо й перевіряємо ще раз: оплата могла прийти після вибірки
                order = qs.select_for_update().filter(pk=pk).first()
                if order is None:
                    continue
                order.status = Order.Status.CANCELED
                order.save()  # Order.save() повертає залишки при скасуванні
                n += 1
        self.stdout.write(f"Скасовано неоплачених замовлень: {n}")
