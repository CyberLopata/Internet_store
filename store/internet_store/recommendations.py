"""Блоки на сторінці товару: «З цим купують» (за реальними замовленнями) і «Схожі товари» (категорія та ціна)."""
from django.db.models import Count

from .models import OrderItem, Product

LIMIT = 4
ORDERS_SAMPLE = 300  # скільки останніх замовлень із цим товаром аналізуємо


def _shop_window(qs):
    return qs.filter(is_active=True).select_related("category").prefetch_related("variants")


def bought_together(product, limit=LIMIT):
    """Товари, які найчастіше замовляють разом із цим (скасовані замовлення не рахуються)."""
    order_ids = list(
        OrderItem.objects.filter(product=product).exclude(order__status="canceled")
        .order_by("-order_id").values_list("order_id", flat=True).distinct()[:ORDERS_SAMPLE])
    if not order_ids:
        return []
    ranked = (OrderItem.objects.filter(order_id__in=order_ids, product__isnull=False).exclude(product=product)
              .values("product").annotate(n=Count("order_id", distinct=True)).order_by("-n", "-product")[:limit * 4])
    ids = [r["product"] for r in ranked]
    by_id = {p.pk: p for p in _shop_window(Product.objects.filter(pk__in=ids))}
    result = [by_id[i] for i in ids if i in by_id and by_id[i].in_stock]
    return result[:limit]


def similar(product, exclude_ids=(), limit=LIMIT):
    """Схожі: та сама категорія (потім сусідні категорії), у наявності, найближчі за ціною."""
    skip = {product.pk, *exclude_ids}
    category = product.category
    scopes = [[category.pk]]
    if category.parent_id:  # сусідні підкатегорії того самого розділу
        scopes.append(category.parent.with_children_ids())
    picked = []
    for scope in scopes:
        candidates = _shop_window(Product.objects.filter(category_id__in=scope)).exclude(pk__in=skip | {p.pk for p in picked})[:80]
        ranked = sorted((p for p in candidates if p.in_stock), key=lambda p: (abs(p.price - product.price), -p.pk))
        picked += ranked[:limit - len(picked)]
        if len(picked) >= limit:
            break
    return picked
