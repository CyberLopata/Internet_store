"""Зміна пароля (кабінет, відновлення, адмінка) відкликає API-токени користувача."""
from django.contrib.auth import get_user_model
from django.db.models.signals import post_save
from django.dispatch import receiver
from rest_framework.authtoken.models import Token


@receiver(post_save, sender=get_user_model(), dispatch_uid="revoke_api_tokens")
def revoke_tokens_on_password_change(sender, instance, created, **kwargs):
    # _password заповнений лише після set_password() і до завершення save()
    if not created and getattr(instance, "_password", None) is not None:
        Token.objects.filter(user=instance).delete()
