"""Захист від перебору паролів: після кількох невдач вхід тимчасово блокується.

Діє всюди, де викликається authenticate(): сайт, адмінка, /api/auth/token/.
Лічильники живуть у кеші Django. Типовий кеш — у пам'яті процесу; якщо запускаєте кілька
воркерів або серверів, налаштуйте спільний CACHES (наприклад, Redis).
"""
import hashlib

from django.conf import settings
from django.core.cache import cache

WINDOW = 15 * 60
MAX_PER_ACCOUNT = 5   # невдач для пари «логін + IP»
MAX_PER_IP = 30       # невдач з однієї адреси по всіх логінах


def client_ip(request):
    if request is None:
        return ""
    if getattr(settings, "BEHIND_PROXY", False):
        forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
        if forwarded:
            return forwarded.split(",")[-1].strip()  # останній запис додає наш проксі
    return request.META.get("REMOTE_ADDR", "")


def _keys(request, username):
    ip = client_ip(request)
    digest = lambda s: hashlib.sha256(s.encode()).hexdigest()  # noqa: E731
    return (("login:a:" + digest(f"{ip}|{username.strip().casefold()}"), MAX_PER_ACCOUNT),
            ("login:i:" + digest(ip), MAX_PER_IP))


def blocked(request, username):
    return any(cache.get(key, 0) >= limit for key, limit in _keys(request, username))


def failed(request, username):
    for key, _ in _keys(request, username):
        cache.add(key, 0, WINDOW)
        try:
            cache.incr(key)
        except ValueError:  # запис щойно зник
            cache.set(key, 1, WINDOW)


def succeeded(request, username):
    cache.delete(_keys(request, username)[0][0])
