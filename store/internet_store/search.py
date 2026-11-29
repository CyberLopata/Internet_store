"""Пошук товарів: усі слова запиту мають зустрітися в назві, описі, категорії, розмірі або кольорі.

Слова від 5 літер шукаються за основою без останніх двох літер, тож «чорні кросівки» знайде «Кросівки … Чорний»."""
from django.db import connection
from django.db.models import Exists, OuterRef, Q

from .models import ProductVariant

MAX_WORDS = 6
SUGGEST_LIMIT = 6


def words(query):
    seen, out = set(), []
    for w in (query or "").split():
        key = w.casefold()
        if key not in seen:
            seen.add(key)
            out.append(w)
    return out[:MAX_WORDS]


def stem(word):
    """Основа слова для пошуку: без двох останніх літер, але не коротше 4 («чорні» → «чорн»)."""
    word = word.casefold()
    return word if len(word) < 5 else word[:max(4, len(word) - 2)]


def search_products(qs, query):
    """Фільтрує queryset товарів за запитом (без урахування регістру, також для кирилиці)."""
    ws = words(query)
    if not ws:
        return qs
    stems = [stem(w) for w in ws]
    if connection.vendor == "sqlite":
        # LIKE в SQLite ігнорує регістр лише для ASCII, тож для кирилиці порівнюємо в Python (це режим розробки).
        variant_text = {}
        for pid, size, color in ProductVariant.objects.filter(is_active=True, product__in=qs).values_list(
                "product_id", "size", "color_name"):
            variant_text.setdefault(pid, []).append(f"{size} {color}")
        ids = []
        for p in qs.select_related("category"):
            text = " ".join((p.name, p.description or "", p.category.name, *variant_text.get(p.pk, []))).casefold()
            if all(w in text for w in stems):
                ids.append(p.pk)
        return qs.filter(pk__in=ids)
    for w in stems:
        variants = ProductVariant.objects.filter(product=OuterRef("pk"), is_active=True).filter(
            Q(size__icontains=w) | Q(color_name__icontains=w))
        qs = qs.filter(Q(name__icontains=w) | Q(description__icontains=w) | Q(category__name__icontains=w) | Exists(variants))
    return qs


def relevance(product, query):
    """Менше = краще: назва починається із запиту, потім слово в назві починається із запиту, потім збіг у назві."""
    name = product.name.casefold()
    q = (query or "").strip().casefold()
    if name.startswith(q):
        return 0
    ws = [w.casefold() for w in words(query)]
    parts = name.replace("«", " ").replace("»", " ").split()
    if ws and all(any(part.startswith(w) for part in parts) for w in ws):
        return 1
    if all(w in name for w in ws):
        return 2
    return 3


def suggest(qs, query, limit=SUGGEST_LIMIT):
    """(список для підказок, загальна кількість збігів). Спершу найрелевантніші, далі ті, що в наявності."""
    matches = list(search_products(qs, query).select_related("category").prefetch_related("variants")[:200])
    matches.sort(key=lambda p: (relevance(p, query), not p.in_stock, p.name.casefold()))
    return matches[:limit], len(matches)
