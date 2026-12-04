import time
from decimal import Decimal

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.core.paginator import Paginator
from django.db.models import Avg, Count, F, Prefetch, Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.utils.http import url_has_allowed_host_and_scheme, urlencode
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST, require_http_methods

from . import filters as catalog_filters
from . import notifications, novaposhta, payments, promos, recommendations, stock_alerts
from .cart import Cart
from .forms import CheckoutForm, ReviewForm
from . import recent as recent_views
from .search import search_products
from .services import OutOfStock, place_order, remember_delivery
from .models import (Category, Order, OrderItem, Product, ProductVariant, ReviewPhoto, StockSubscription,
                     full_name, get_profile)

PAGE_SIZE = 12



def index(request):
    hits = Product.objects.filter(is_active=True, is_hit=True).select_related("category").prefetch_related("variants")
    sub_ids = hits.values_list("category_id", flat=True)
    tabs = Category.objects.filter(pk__in=sub_ids)
    tab = request.GET.get("tab")
    if tab:
        hits = hits.filter(category__slug=tab)
    return render(request, "index.html", {
        "hits": hits[:8],
        "tabs": tabs,
        "active_tab": tab,
        "tiles": Category.objects.filter(parent__isnull=True),
        "recent": recent_views.recent_products(request),
    })


def catalog(request, slug=None):
    products = Product.objects.filter(is_active=True).select_related("category").prefetch_related("variants")
    category = None
    title = "Усі товари"
    if slug:
        category = get_object_or_404(Category, slug=slug)
        products = products.filter(category_id__in=category.with_children_ids())
        title = category.name
    q = request.GET.get("q", "").strip()
    if q:
        products = search_products(products, q)
        title = f"Пошук: {q}"
    elif request.GET.get("sale") and not category:
        title = "SALE"
    flt = catalog_filters.parse(request.GET)
    facets = catalog_filters.facets(products)  # варіанти для фільтрів беремо до їх застосування
    products = catalog_filters.apply(products, flt)
    sort = request.GET.get("sort", "")
    if sort not in catalog_filters.SORTS:
        sort = ""
    products = catalog_filters.order(products, sort)
    page = Paginator(products, PAGE_SIZE).get_page(request.GET.get("page"))
    params = request.GET.copy()
    params.pop("page", None)
    reset = request.path + (f"?q={urlencode({'q': q})[2:]}" if q else "")
    return render(request, "catalog.html", {
        "category": category,
        "title": title,
        "page": page,
        "q": q,
        "sort": sort,
        "sorts": [(key, label) for key, (label, _) in catalog_filters.SORTS.items()],
        "f": flt,
        "facets": facets,
        "selected_sizes": {x.casefold() for x in flt.sizes},
        "selected_colors": {x.casefold() for x in flt.colors},
        "reset_url": reset,
        "querystring": params.urlencode(),
        "subcategories": category.children.all() if category else Category.objects.filter(parent__isnull=True),
    })


def product_detail(request, slug):
    product = get_object_or_404(Product.objects.select_related("category").prefetch_related("variants"), slug=slug, is_active=True)
    together = recommendations.bought_together(product)
    related = recommendations.similar(product, exclude_ids=[p.pk for p in together])
    recent = recent_views.recent_products(request, exclude=product.pk)
    recent_views.remember(request, product)
    initial = {"name": request.user.first_name} if request.user.is_authenticated else None
    form = ReviewForm(request.POST if request.method == "POST" else None,
                      request.FILES if request.method == "POST" else None, initial=initial)
    just_reviewed = False
    if request.method == "POST" and form.is_valid():
        if form.cleaned_data["website"]:
            return redirect(f"{product.get_absolute_url()}#reviews")
        review = form.save(commit=False)
        review.product = product
        files = form.cleaned_data["photos"]
        created = []
        try:
            with transaction.atomic():
                review.save()
                for n, f in enumerate(files):
                    created.append(ReviewPhoto.objects.create(review=review, image=f, order=n))
        except Exception:  # напр. пошкоджений файл: нічого не лишаємо, ні відгуку, ні файлів
            for ph in created:
                ph.image.storage.delete(ph.image.name)
            form.add_error("photos", "Не вдалося обробити фото. Спробуйте інший файл.")
        else:
            return redirect(f"{product.get_absolute_url()}?reviewed={'photos' if files else '1'}#reviews")

    photos = [p for p in product.photos.all() if p.image]
    # нейтральні фото показуються одразу; фото кольору — лише коли покупець обирає цей колір
    gallery = ([product.image.url] if product.image else []) + [p.image.url for p in photos if not p.color]
    gallery_colors = {}
    for name in dict.fromkeys(v.color_name for v in product.active_variants if v.color_name):
        urls = [p.image.url for p in photos if p.color.lower() == name.lower()]
        if urls:
            gallery_colors[name] = urls
    reviews = product.reviews.filter(is_published=True).prefetch_related(
        Prefetch("photos", queryset=ReviewPhoto.objects.filter(is_approved=True), to_attr="approved_photos"))
    review_stats = reviews.aggregate(total=Count("pk"), average=Avg("rating"))
    variants_data = [{
        "id": v.pk, "size": v.size, "color": v.color_name, "hex": v.color_hex, "stock": v.stock,
        "price": float(v.effective_price),
    } for v in product.active_variants]
    return render(request, "product_detail.html", {
        "product": product,
        "sold_out_variants": [v for v in product.active_variants if v.stock <= 0],
        "variants_data": variants_data,
        "bought_together": together,
        "related": related,
        "gallery": gallery,
        "gallery_colors": gallery_colors,
        "recent": recent,
        "has_photos": bool(gallery or gallery_colors),
        "reviews": reviews,
        "reviews_total": review_stats["total"],
        "rating_avg": review_stats["average"],
        "form": form,
        "just_reviewed": request.GET.get("reviewed") in ("1", "photos"),
        "reviewed_photos": request.GET.get("reviewed") == "photos",
    })


SUBSCRIBE_LIMIT_PER_HOUR = 10


@require_POST
def stock_subscribe(request):
    """«Повідомити про наявність»: запам'ятовує email для товару (конкретного варіанту або будь-якого)."""
    raw_product = request.POST.get("product", "").strip()
    product = Product.objects.filter(pk=raw_product, is_active=True).first() if raw_product.isdigit() else None
    back = product.get_absolute_url() if product else "catalog"
    if product is None or request.POST.get("website"):  # без товару або спрацювала приманка
        return _back(request, fallback=back)
    try:
        validate_email(request.POST.get("email", "").strip())
    except ValidationError:
        messages.error(request, "Вкажіть коректний email.")
        return _back(request, fallback=back)
    email = request.POST["email"].strip().lower()
    variant = None
    raw = request.POST.get("variant", "").strip()
    if raw:
        variant = product.variants.filter(pk=raw if raw.isdigit() else 0, is_active=True).first()
        if variant is None:
            return _back(request, fallback=back)
    # чекати немає чого, якщо обраний варіант є (а для «будь-якого» — якщо немає жодного розпроданого)
    already = variant.stock > 0 if variant is not None else not any(v.stock <= 0 for v in product.active_variants)
    if already:
        messages.info(request, "Цей варіант уже є в наявності — можна додати його до кошика.")
        return _back(request, fallback=back)
    now = time.time()
    recent = [t for t in request.session.get("stock_subs", []) if now - t < 3600]
    if len(recent) >= SUBSCRIBE_LIMIT_PER_HOUR:
        messages.error(request, "Забагато запитів. Спробуйте пізніше.")
        return _back(request, fallback=back)
    active = StockSubscription.objects.filter(email=email, notified_at__isnull=True)
    if not active.filter(product=product, variant=variant).exists():
        if active.count() >= stock_alerts.MAX_ACTIVE_PER_EMAIL:
            messages.error(request, "Для цього email уже створено забагато підписок.")
            return _back(request, fallback=back)
        StockSubscription.objects.create(
            product=product, variant=variant, email=email, user=request.user if request.user.is_authenticated else None)
        request.session["stock_subs"] = [*recent, now]
    messages.success(request, f"Готово! Напишемо на {email}, щойно товар з'явиться.")  # однаково для нової й наявної підписки
    return _back(request, fallback=back)


def stock_unsubscribe(request, tok):
    sub = stock_alerts.sub_from_token(tok)
    if request.method == "POST":
        if sub:
            sub.delete()
        return render(request, "stock_unsubscribed.html", {"done": True})
    return render(request, "stock_unsubscribed.html", {"sub": sub})


def _back(request, fallback="cart"):
    nxt = request.POST.get("next", "")
    if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}):
        return redirect(nxt)
    return redirect(fallback)


@require_POST
def recent_clear(request):
    recent_views.clear(request)
    return _back(request, fallback="index")


def _is_ajax(request):
    return request.headers.get("X-Requested-With") == "XMLHttpRequest"


def _drawer_response(request):
    """Вміст висувного кошика + кількість товарів для бейджа в шапці."""
    cart = Cart(request)
    items = list(cart.items())  # спершу items(): він прибирає неактивні товари
    html = render_to_string(
        "partials/_cart_drawer_body.html",
        {"items": items, **_totals(request, items)},
        request=request,
    )
    return JsonResponse({"count": len(cart), "html": html})


def _totals(request, items):
    """Контекст сум із урахуванням застосованого промокоду."""
    subtotal = sum((i["subtotal"] for i in items), Decimal("0"))
    promo, discount, error = promos.current(request, items)
    if error:
        messages.warning(request, error)
    return {"promo": promo, "discount": discount, "subtotal": subtotal, "total": subtotal - discount,
            "promo_error": error}


def cart_detail(request):
    items = list(Cart(request).items())
    return render(request, "cart.html", {"items": items, **_totals(request, items)})


@require_POST
def promo_apply(request):
    items = list(Cart(request).items())
    try:
        promo = promos.apply_code(request, request.POST.get("code", ""), items)
        messages.success(request, f"Промокод {promo.code} застосовано ({promo.description}).")
    except promos.PromoError as e:
        messages.error(request, str(e))
    return _back(request, fallback="cart")


@require_POST
def promo_remove(request):
    promos.remove_code(request)
    return _back(request, fallback="cart")


def cart_drawer(request):
    return _drawer_response(request)


def _cart_add_error(request, product, text):
    """Помилка додавання: AJAX отримує 400 (і сторінка сама перейде на звичайну відправку форми)."""
    if _is_ajax(request):
        return JsonResponse({"error": text}, status=400)
    messages.error(request, text)
    return redirect(product.get_absolute_url())


@require_POST
def cart_add(request, pk):
    product = get_object_or_404(Product, pk=pk, is_active=True)
    try:
        qty = max(1, int(request.POST.get("quantity", 1)))
    except ValueError:
        qty = 1
    variant = None
    options = product.active_variants
    if options:  # для товару з варіантами обов'язково обрати розмір/колір
        wanted = request.POST.get("variant", "")
        variant = next((v for v in options if str(v.pk) == wanted), None)
        if variant is None:
            return _cart_add_error(request, product, "Оберіть розмір і колір, перш ніж додати товар до кошика.")
        if variant.stock <= 0:
            return _cart_add_error(request, product, "Цього варіанту немає в наявності.")
    in_cart = Cart(request).add(product, qty, variant)
    if _is_ajax(request):
        return _drawer_response(request)
    name = f"{product.name} ({variant.label})" if variant else product.name
    if variant and in_cart >= variant.stock:
        messages.warning(request, f"«{name}» у кошику: {in_cart} шт. — це весь залишок.")
    else:
        messages.success(request, f"«{name}» додано до кошика")
    return _back(request)


@require_POST
def cart_update(request, key):
    try:
        qty = int(request.POST.get("quantity", 1))
    except ValueError:
        qty = 1
    Cart(request).set(key, qty)
    if _is_ajax(request):
        return _drawer_response(request)
    return redirect("cart")


@require_POST
def cart_remove(request, key):
    Cart(request).remove(key)
    if _is_ajax(request):
        return _drawer_response(request)
    return redirect("cart")


def _checkout_initial(user):
    """Дані покупця для автозаповнення форми оформлення."""
    profile = get_profile(user)
    return {
        "name": full_name(user) or user.first_name, "phone": profile.phone, "email": user.email,
        "city": profile.city, "address": profile.address,
    }

def checkout(request):
    cart = Cart(request)
    items = list(cart.items())
    changed = cart.pop_changed()
    if changed:
        messages.warning(request, "Наявність змінилася, тому ми оновили ваш кошик. Перевірте товари й суму.")
    if not items:
        messages.info(request, "Кошик порожній")
        return redirect("catalog")
    if changed and request.method == "POST":
        return redirect("cart")  # не оформлюємо мовчки інше замовлення, ніж бачив покупець
    initial = _checkout_initial(request.user) if request.user.is_authenticated else None
    form = CheckoutForm(request.POST or None, initial=initial, online_enabled=payments.enabled())
    totals = _totals(request, items)
    if request.method == "POST" and totals["promo_error"]:
        # код став недійсним: не оформлюємо мовчки без знижки, а показуємо покупцеві нову суму
        return redirect("checkout")
    if request.method == "POST" and form.is_valid():
        try:
            order = place_order(form.save(commit=False), items, request.user, promo=totals["promo"])
        except OutOfStock as e:
            messages.error(request, f"{e} Перегляньте кошик.")
            return redirect("cart")
        except promos.PromoError as e:  # напр. код «один раз на покупця» і email/телефон уже використовували
            promos.remove_code(request)
            messages.error(request, f"{e} Промокод знято, перевірте суму.")
            return redirect("checkout")
        if request.user.is_authenticated:
            remember_delivery(request.user, order)
        cart.clear()
        request.session["last_order"] = order.pk
        if order.payment_method == Order.PaymentMethod.ONLINE:
            return redirect("order_pay", pk=order.pk)
        return redirect("order_success", pk=order.pk)
    return render(request, "checkout.html", {
        "form": form, "items": items, **totals, "np_enabled": novaposhta.enabled(),
    })


def order_pay(request, pk):
    """Автоматична форма-перехід на платіжну сторінку LiqPay (де доступний Google Pay)."""
    if request.session.get("last_order") != pk:
        return redirect("index")
    order = get_object_or_404(Order, pk=pk)
    if (order.payment_method != Order.PaymentMethod.ONLINE or not payments.enabled()
            or order.payment_status == Order.PaymentStatus.PAID or order.status == Order.Status.CANCELED):
        return redirect("order_success", pk=pk)
    if order.payment_status != Order.PaymentStatus.PENDING:
        order.payment_status = Order.PaymentStatus.PENDING
        order.save(update_fields=["payment_status"])
    fields = payments.build_form(
        order,
        return_url=request.build_absolute_uri(reverse("order_return", args=[pk])),
        service_url=request.build_absolute_uri(reverse("liqpay_callback")),
    )
    return render(request, "order_pay.html", {"order": order, "pay_url": payments.PAY_URL, "fields": fields})


@csrf_exempt
@require_http_methods(["GET", "POST"])
def order_return(request, pk):
    # LiqPay повертає покупця сюди (GET або POST); нічого не підтверджуємо, лише показуємо поточний статус.
    return redirect("order_success", pk=pk)


@csrf_exempt
@require_POST
def liqpay_callback(request):
    """Серверне повідомлення від LiqPay. Єдине місце, де замовлення стає «оплаченим»."""
    payload = payments.verify_callback(request) if payments.enabled() else None
    if payload is None or not payments.apply_callback(payload):
        return HttpResponse(status=400)
    return HttpResponse("OK")


@require_POST
def order_cancel(request, pk):
    """Покупець скасовує власне замовлення: товар повертається на склад (див. Order.save)."""
    order = get_object_or_404(Order, pk=pk)
    is_owner = request.user.is_authenticated and order.user_id == request.user.pk
    if not is_owner and request.session.get("last_order") != pk:
        raise Http404
    with transaction.atomic():
        order = Order.objects.select_for_update().get(pk=pk)  # блокування: подвійний клік не поверне товар двічі
        if order.status == Order.Status.CANCELED:
            messages.info(request, f"Замовлення №{pk} уже скасовано.")
        elif order.customer_can_cancel:
            order.status = Order.Status.CANCELED
            order.save()
            messages.success(request, f"Замовлення №{pk} скасовано.")
            transaction.on_commit(lambda: notifications.order_cancelled_by_customer(pk))
        elif order.payment_status == Order.PaymentStatus.PAID:
            messages.error(request, "Оплачене замовлення скасовується через підтримку: зв'яжіться з нами, "
                                    "і ми повернемо кошти.")
        else:
            messages.error(request, "Це замовлення вже в роботі, тому скасувати його онлайн не можна. Зв'яжіться з нами.")
    if is_owner:
        return redirect("account_order", pk=pk)
    return redirect("order_success", pk=pk)


def order_success(request, pk):
    # показуємо лише власне замовлення з поточної сесії
    if request.session.get("last_order") != pk:
        return redirect("index")
    order = get_object_or_404(Order, pk=pk)
    return render(request, "order_success.html", {"order": order})
