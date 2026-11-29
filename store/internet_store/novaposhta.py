"""Довідники Нової пошти: пошук міст і відділень (БЕЗ створення ТТН).

Працює лише якщо в налаштуваннях задано NOVA_POSHTA_API_KEY. Відповіді кешуються,
помилки мережі/API перетворюються на NovaPoshtaError (вітрина тоді просто
показує звичайні поля для ручного введення).
"""
import hashlib
import json
import logging
import urllib.request

from django.conf import settings
from django.core.cache import cache

log = logging.getLogger(__name__)

API_URL = "https://api.novaposhta.ua/v2.0/json/"
TIMEOUT = 6
CACHE_TTL = 60 * 60 * 24
MIN_LEN = 2
CITY_LIMIT = 15
WH_LIMIT = 50


class NovaPoshtaError(Exception):
    pass


def enabled():
    return bool(getattr(settings, "NOVA_POSHTA_API_KEY", ""))


def _call(model, method, props):
    payload = json.dumps({
        "apiKey": getattr(settings, "NOVA_POSHTA_API_KEY", ""),
        "modelName": model,
        "calledMethod": method,
        "methodProperties": props,
    }).encode()
    req = urllib.request.Request(API_URL, payload, {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:  # мережа, таймаут, не-JSON
        log.warning("Nova Poshta %s/%s failed: %s", model, method, exc)
        raise NovaPoshtaError(str(exc)) from exc
    if not isinstance(data, dict) or not data.get("success"):
        errors = data.get("errors") if isinstance(data, dict) else None
        raise NovaPoshtaError(str(errors or "bad response"))
    return data.get("data") or []


def _cached(key, fn, ttl=CACHE_TTL):
    key = "np:" + hashlib.md5(key.encode()).hexdigest()
    hit = cache.get(key)
    if hit is not None:
        return hit
    value = fn()
    cache.set(key, value, ttl)
    return value


def search_cities(query):
    q = (query or "").strip()[:60]
    if len(q) < MIN_LEN or not enabled():
        return []

    def load():
        data = _call("Address", "searchSettlements", {"CityName": q, "Limit": CITY_LIMIT, "Page": 1})
        out = []
        for block in data:
            for a in (block.get("Addresses") or []) if isinstance(block, dict) else []:
                ref = a.get("DeliveryCity")
                if not ref or not a.get("Warehouses"):
                    continue  # населені пункти без відділень нам не підходять
                out.append({
                    "ref": ref,
                    "name": a.get("MainDescription") or "",
                    "present": a.get("Present") or a.get("MainDescription") or "",
                })
        return out

    return _cached(f"c:{q.casefold()}", load)


def search_warehouses(city_ref, query=""):
    ref = (city_ref or "").strip()[:64]
    q = (query or "").strip()[:60]
    if not ref or not enabled():
        return []

    def load():
        props = {"CityRef": ref, "Limit": WH_LIMIT, "Page": 1, "Language": "UA"}
        if q:
            props["FindByString"] = q
        data = _call("Address", "getWarehouses", props)
        return [{
            "ref": w.get("Ref") or "",
            "number": str(w.get("Number") or ""),
            "name": w.get("Description") or "",
        } for w in data if isinstance(w, dict) and w.get("Description")]

    return _cached(f"w:{ref}:{q.casefold()}", load)


# ───────────────────────── відстеження посилки ─────────────────────────

TRACK_TTL = 5 * 60            # посилка в дорозі: оновлюємо не частіше, ніж раз на 5 хвилин
TRACK_TTL_DONE = 6 * 60 * 60  # отримана: статус уже не зміниться
DELIVERED_CODES = {"9", "10", "11"}
ARRIVED_CODES = {"7", "8"}
PROBLEM_CODES = {"2", "3", "102", "103", "105"}


def _state(code):
    """Група статусу — лише для кольору позначки; текст статусу береться з відповіді Нової пошти."""
    if code in DELIVERED_CODES:
        return "delivered"
    if code in ARRIVED_CODES:
        return "arrived"
    if code in PROBLEM_CODES:
        return "problem"
    return "transit"


def track(ttn):
    """Статус посилки за ТТН: {"number", "status", "code", "state", "warehouse"} або None. Кидає NovaPoshtaError."""
    ttn = "".join(ch for ch in str(ttn or "") if ch.isdigit())
    if len(ttn) != 14 or not enabled():
        return None
    key = f"t:{ttn}"
    cache_key = "np:" + hashlib.md5(key.encode()).hexdigest()
    hit = cache.get(cache_key)
    if hit is not None:
        return hit
    data = _call("TrackingDocument", "getStatusDocuments", {"Documents": [{"DocumentNumber": ttn}]})
    item = data[0] if data and isinstance(data[0], dict) else {}
    if not item.get("Status"):
        return None
    code = str(item.get("StatusCode") or "")
    result = {"number": ttn, "status": str(item["Status"])[:200], "code": code, "state": _state(code),
              "warehouse": str(item.get("WarehouseRecipient") or "")[:200]}
    cache.set(cache_key, result, TRACK_TTL_DONE if code in DELIVERED_CODES else TRACK_TTL)
    return result


def tracking_for(order):
    """Для сторінки замовлення: статус або None. Збій Нової пошти не ламає сторінку."""
    if not order.ttn or order.status == order.Status.CANCELED:
        return None
    try:
        return track(order.ttn)
    except NovaPoshtaError:
        return None
