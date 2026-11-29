"""Фільтри каталогу: ціна, розмір, колір, наявність, SALE; а також варіанти сортування."""
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from django.db.models import Exists, F, Max, Min, OuterRef

from .colors import hex_for_name
from .models import ProductVariant

SORTS = {
    "": ("За новизною", None),
    "price": ("Спочатку дешевші", ("price", "name")),
    "-price": ("Спочатку дорожчі", ("-price", "name")),
    "name": ("За назвою", ("name",)),
    "reviews": ("За кількістю відгуків", ("-reviews_count", "name")),
}
MAX_CHOICES = 30  # скільки значень розміру/кольору приймаємо з адреси


def _decimal(value):
    try:
        d = Decimal(str(value).strip().replace(",", ".").replace(" ", ""))
    except (InvalidOperation, ValueError):
        return None
    return d if d.is_finite() and 0 <= d < Decimal("100000000") else None


@dataclass
class Filters:
    price_min: Decimal = None
    price_max: Decimal = None
    sizes: list = field(default_factory=list)
    colors: list = field(default_factory=list)
    in_stock: bool = False
    sale: bool = False

    @property
    def active_count(self):
        """Скільки груп фільтрів задано (для підпису «Фільтри (3)»)."""
        return sum(bool(x) for x in (self.price_min is not None, self.price_max is not None, self.sizes,
                                     self.colors, self.in_stock, self.sale))


def parse(params):
    """Читає фільтри з QueryDict; некоректні значення мовчки ігноруються."""
    def many(name):
        seen, out = set(), []
        for v in params.getlist(name):
            v = v.strip()
            if v and v.casefold() not in seen and len(v) <= 60:
                seen.add(v.casefold())
                out.append(v)
        return out[:MAX_CHOICES]

    lo, hi = _decimal(params.get("price_min", "")), _decimal(params.get("price_max", ""))
    if lo is not None and hi is not None and lo > hi:
        lo, hi = hi, lo
    return Filters(price_min=lo, price_max=hi, sizes=many("size"), colors=many("color"),
                   in_stock=bool(params.get("in_stock")), sale=bool(params.get("sale")))


def _spellings(qs, column, wanted):
    """Усі написання значення в базі (різний регістр): SQLite не вміє порівнювати кирилицю без регістру."""
    folded = {w.casefold() for w in wanted}
    values = ProductVariant.objects.filter(product__in=qs, is_active=True).values_list(column, flat=True).distinct()
    return [v for v in values if v and v.casefold() in folded]


def apply(qs, f):
    if f.sale:
        qs = qs.filter(old_price__gt=F("price"))
    if f.price_min is not None:
        qs = qs.filter(price__gte=f.price_min)
    if f.price_max is not None:
        qs = qs.filter(price__lte=f.price_max)
    variants = ProductVariant.objects.filter(product=OuterRef("pk"), is_active=True)
    if f.sizes or f.colors:
        match = variants.filter(stock__gt=0)  # розмір і колір мають збігатися в одному варіанті, який є в наявності
        if f.sizes:
            match = match.filter(size__in=_spellings(qs, "size", f.sizes) or [None])
        if f.colors:
            match = match.filter(color_name__in=_spellings(qs, "color_name", f.colors) or [None])
        qs = qs.filter(Exists(match))
    if f.in_stock:
        # товар без варіантів вважається наявним (як і на картці товару)
        qs = qs.filter(~Exists(variants) | Exists(variants.filter(stock__gt=0)))
    return qs


def _size_key(size):
    nums = re.findall(r"\d+(?:[.,]\d+)?", size)
    return (0, float(nums[0].replace(",", ".")), size.casefold()) if nums else (1, 0, size.casefold())


def facets(qs):
    """Доступні розміри, кольори та діапазон цін для товарів у qs (до застосування фільтрів)."""
    rows = ProductVariant.objects.filter(product__in=qs, is_active=True, stock__gt=0).values_list(
        "size", "color_name", "color_hex")
    sizes, colors = {}, {}
    for size, color, hexcode in rows:
        if size:
            sizes.setdefault(size.casefold(), size.strip())
        if color:
            colors.setdefault(color.casefold(), {"name": color.strip(), "hex": hexcode or hex_for_name(color)})
    bounds = qs.aggregate(lo=Min("price"), hi=Max("price"))
    return {
        "sizes": sorted(sizes.values(), key=_size_key),
        "colors": sorted(colors.values(), key=lambda c: c["name"].casefold()),
        "price_min": bounds["lo"], "price_max": bounds["hi"],
    }


def order(qs, sort):
    fields = SORTS.get(sort, SORTS[""])[1]
    return qs.order_by(*fields) if fields else qs
