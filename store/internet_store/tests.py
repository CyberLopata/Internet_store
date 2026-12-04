import json
import re
from decimal import Decimal

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import Order, Product, ProductImage, ProductVariant, Review, ReviewPhoto


def register_and_verify(client, **data):
    """Повний шлях реєстрації: форма → лист із кодом → введення коду. Повертає відповідь останнього кроку."""
    from django.core import mail
    r = client.post(reverse("register"), data)
    if r.status_code != 302 or not mail.outbox:
        return r
    code = re.search(r"\b(\d{6})\b", mail.outbox[-1].body).group(1)
    return client.post(reverse("register_verify"), {"code": code})


class ShopFlowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_shop", verbosity=0)

    def test_pages_ok(self):
        p = Product.objects.first()
        for url in [reverse("index"), reverse("catalog"), reverse("catalog_category", args=["spalnya"]),
                    reverse("catalog") + "?sale=1&q=Ковдра&sort=-price", p.get_absolute_url(),
                    reverse("cart"), reverse("about"), reverse("delivery"), reverse("returns"), reverse("contacts")]:
            self.assertEqual(self.client.get(url).status_code, 200, url)

    def test_cart_and_checkout(self):
        p = Product.objects.get(slug="podushka-comfort")
        self.client.post(reverse("cart_add", args=[p.pk]), {"quantity": 2})
        self.assertContains(self.client.get(reverse("cart")), "878")
        r = self.client.post(reverse("checkout"), {
            "name": "Іван", "phone": "+380501112233", "city": "Київ", "address": "НП №1"})
        order = Order.objects.get()
        self.assertRedirects(r, reverse("order_success", args=[order.pk]))
        self.assertEqual(order.total, 878)
        self.assertEqual(order.items.get().quantity, 2)
        self.assertContains(self.client.get(reverse("cart")), "порожній")

    def test_ajax_add_returns_drawer_json(self):
        p = Product.objects.get(slug="podushka-comfort")
        r = self.client.post(reverse("cart_add", args=[p.pk]), {"quantity": 2},
                             headers={"X-Requested-With": "XMLHttpRequest"})
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertEqual(data["count"], 2)
        self.assertIn(p.name, data["html"])
        self.assertIn("878", data["html"])
        self.assertIn(reverse("checkout"), data["html"])

    def test_plain_add_still_redirects_with_message(self):
        p = Product.objects.get(slug="podushka-comfort")
        r = self.client.post(reverse("cart_add", args=[p.pk]), {"next": reverse("catalog")})
        self.assertRedirects(r, reverse("catalog"))

    def test_ajax_update_and_remove(self):
        p = Product.objects.get(slug="podushka-comfort")
        ajax = {"X-Requested-With": "XMLHttpRequest"}
        self.client.post(reverse("cart_add", args=[p.pk]), {"quantity": 3}, headers=ajax)
        data = self.client.post(reverse("cart_update", args=[p.pk]), {"quantity": 2}, headers=ajax).json()
        self.assertEqual(data["count"], 2)
        data = self.client.post(reverse("cart_remove", args=[p.pk]), headers=ajax).json()
        self.assertEqual(data["count"], 0)
        self.assertIn("порожній", data["html"])

    def test_drawer_endpoint(self):
        data = self.client.get(reverse("cart_drawer")).json()
        self.assertEqual(data["count"], 0)
        self.assertIn("порожній", data["html"])

    def test_theme_toggle_is_rendered(self):
        html = self.client.get(reverse("index")).content.decode()
        self.assertIn("data-theme-toggle", html)
        self.assertIn('localStorage.getItem("theme")', html)

    def test_success_page_is_private(self):
        order = Order.objects.create(name="x", phone="1", city="c", address="a")
        r = self.client.get(reverse("order_success", args=[order.pk]))
        self.assertRedirects(r, reverse("index"))


class ProductImageTests(TestCase):
    def test_additional_images_are_rendered_in_product_gallery(self):
        from io import BytesIO

        from django.core.files.uploadedfile import SimpleUploadedFile
        from PIL import Image

        from .models import Category

        buf = BytesIO()
        Image.new("RGB", (20, 20), "blue").save(buf, format="PNG")
        category = Category.objects.create(name="Тест", slug="gallery-test")
        product = Product.objects.create(
            category=category, name="Галерея", slug="gallery-test", price=10,
        )
        photo = ProductImage.objects.create(
            product=product,
            image=SimpleUploadedFile("gallery.png", buf.getvalue(), content_type="image/png"),
        )
        try:
            self.assertContains(self.client.get(product.get_absolute_url()), photo.image.url)
        finally:
            product.delete()

    def test_upload_is_converted_to_webp_in_media(self):
        from io import BytesIO
        from pathlib import Path

        from django.conf import settings
        from django.core.files.uploadedfile import SimpleUploadedFile
        from PIL import Image

        from .models import Category

        buf = BytesIO()
        Image.new("RGB", (2000, 1000), "red").save(buf, format="PNG")
        cat = Category.objects.create(name="Тест", slug="test-cat")
        p = Product.objects.create(
            category=cat, name="Фото", slug="photo-test", price=10,
            image=SimpleUploadedFile("big.png", buf.getvalue(), content_type="image/png"),
        )
        try:
            self.assertTrue(p.image.name.endswith(".webp"))
            path = Path(settings.PRODUCT_IMAGES_DIR) / p.image.name
            self.assertTrue(path.exists())
            with Image.open(path) as im:
                self.assertEqual(im.format, "WEBP")
                self.assertLessEqual(max(im.size), 1200)
            self.assertTrue(p.image.url.startswith("/media/"))
            self.assertContains(self.client.get(p.get_absolute_url()), p.image.url)
            self.assertEqual(self.client.get(p.image.url).status_code, 200)
        finally:
            p.delete()
        self.assertFalse(path.exists())


class ReviewTests(TestCase):
    def test_review_is_published_and_shown_after_submission(self):
        from .models import Category

        category = Category.objects.create(name="Відгуки", slug="review-test")
        product = Product.objects.create(
            category=category, name="Тестовий товар", slug="review-test", price=10,
        )
        response = self.client.post(product.get_absolute_url(), {
            "name": "Іван",
            "rating": "5",
            "text": "Якісний товар",
            "website": "",
        })

        self.assertRedirects(response, f"{product.get_absolute_url()}?reviewed=1#reviews")
        review = Review.objects.get(product=product)
        self.assertTrue(review.is_published)
        self.assertEqual(review.stars, "★★★★★")
        self.assertEqual(Product.objects.get(pk=product.pk).reviews_count, 1)
        self.assertContains(self.client.get(product.get_absolute_url() + "?reviewed=1"), review.text)

    def test_honeypot_submission_is_ignored(self):
        from .models import Category

        category = Category.objects.create(name="Відгуки", slug="review-spam-test")
        product = Product.objects.create(
            category=category, name="Тестовий товар", slug="review-spam-test", price=10,
        )
        self.client.post(product.get_absolute_url(), {
            "name": "Bot",
            "rating": "5",
            "text": "Spam review",
            "website": "http://example.invalid",
        })

        self.assertFalse(Review.objects.filter(product=product).exists())


class AccountTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_shop", verbosity=0)

    def register(self, email="Anna@Example.com", pw="Str0ng-pass-91"):
        return register_and_verify(self.client, last_name="Коваль", first_name="Анна", patronymic="Іванівна", email=email, phone="+380501112233",
                                   password1=pw, password2=pw)

    def test_register_logs_in_and_creates_profile(self):
        r = self.register()
        self.assertRedirects(r, reverse("account"))
        from django.contrib.auth import get_user_model
        u = get_user_model().objects.get(username="anna@example.com")
        self.assertEqual(u.profile.phone, "+380501112233")
        self.assertEqual(int(self.client.session["_auth_user_id"]), u.pk)

    def test_duplicate_email_case_insensitive(self):
        self.register()
        self.client.logout()
        r = self.register(email="ANNA@example.com")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "уже існує")

    def test_weak_password_and_mismatch(self):
        r = self.register(pw="12345678")
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_honeypot_creates_nothing(self):
        from django.contrib.auth import get_user_model
        self.client.post(reverse("register"), {
            "first_name": "Bot", "last_name": "Bot", "email": "bot@example.com", "password1": "Str0ng-pass-91",
            "password2": "Str0ng-pass-91", "website": "http://spam"})
        self.assertFalse(get_user_model().objects.filter(email="bot@example.com").exists())

    def test_login_by_email_any_case_and_wrong_password(self):
        self.register()
        self.client.logout()
        bad = self.client.post(reverse("login"), {"username": "anna@example.com", "password": "nope"})
        self.assertContains(bad, "Невірний email або пароль")
        ok = self.client.post(reverse("login"), {"username": "ANNA@example.com", "password": "Str0ng-pass-91"})
        self.assertRedirects(ok, reverse("account"))

    def test_login_next_safe_and_open_redirect_blocked(self):
        self.register()
        self.client.logout()
        data = {"username": "anna@example.com", "password": "Str0ng-pass-91"}
        r = self.client.post(reverse("login") + "?next=/cart/", data)
        self.assertRedirects(r, "/cart/", fetch_redirect_response=False)
        self.client.logout()
        r = self.client.post(reverse("login") + "?next=https://evil.com/", data)
        self.assertRedirects(r, reverse("account"), fetch_redirect_response=False)

    def test_protected_pages_redirect_to_login(self):
        for name in ("account", "account_orders", "password_change"):
            r = self.client.get(reverse(name))
            self.assertEqual(r.status_code, 302)
            self.assertIn(reverse("login"), r["Location"])

    def test_logout_is_post_only(self):
        self.register()
        self.assertEqual(self.client.get(reverse("logout")).status_code, 405)
        self.client.post(reverse("logout"))
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_checkout_as_user_links_order_and_prefills(self):
        self.register()
        p = Product.objects.first()
        self.client.post(reverse("cart_add", args=[p.pk]))
        page = self.client.get(reverse("checkout"))
        self.assertContains(page, "+380501112233")
        r = self.client.post(reverse("checkout"), {
            "name": "Анна", "phone": "+380501112233", "email": "anna@example.com",
            "city": "Київ", "address": "Відділення 5", "comment": ""})
        self.assertEqual(r.status_code, 302)
        order = Order.objects.get()
        self.assertEqual(order.user.username, "anna@example.com")
        order.user.profile.refresh_from_db()
        self.assertEqual(order.user.profile.city, "Київ")
        self.assertContains(self.client.get(reverse("account_orders")), f"№{order.pk}")

    def test_guest_checkout_still_works(self):
        p = Product.objects.first()
        self.client.post(reverse("cart_add", args=[p.pk]))
        r = self.client.post(reverse("checkout"), {
            "name": "Гість", "phone": "+380991112233", "email": "", "city": "Львів",
            "address": "Склад 1", "comment": ""})
        self.assertEqual(r.status_code, 302)
        self.assertIsNone(Order.objects.get().user)

    def test_cannot_view_other_users_order(self):
        self.register()
        p = Product.objects.first()
        self.client.post(reverse("cart_add", args=[p.pk]))
        self.client.post(reverse("checkout"), {
            "name": "Анна", "phone": "1", "email": "", "city": "К", "address": "А", "comment": ""})
        order = Order.objects.get()
        self.client.logout()
        self.register(email="bob@example.com")
        self.assertEqual(self.client.get(reverse("account_order", args=[order.pk])).status_code, 404)

    def test_profile_update_and_email_conflict(self):
        self.register()
        self.client.logout()
        self.register(email="bob@example.com")
        r = self.client.post(reverse("account"), {
            "first_name": "Bob", "last_name": "", "email": "anna@example.com",
            "phone": "", "city": "", "address": ""})
        self.assertContains(r, "іншим акаунтом")
        r = self.client.post(reverse("account"), {
            "first_name": "Bob", "last_name": "B", "email": "bob2@example.com",
            "phone": "1", "city": "К", "address": "А"})
        self.assertRedirects(r, reverse("account"))
        from django.contrib.auth import get_user_model
        self.assertTrue(get_user_model().objects.filter(username="bob2@example.com").exists())

    def test_password_change_and_reset_email(self):
        from django.core import mail
        self.register()
        mail.outbox.clear()  # лист із кодом реєстрації не рахуємо
        r = self.client.post(reverse("password_change"), {
            "old_password": "Str0ng-pass-91", "new_password1": "Another-pass-77", "new_password2": "Another-pass-77"})
        self.assertRedirects(r, reverse("account"))
        self.client.post(reverse("password_reset"), {"email": "anna@example.com"})
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("/account/reset/", mail.outbox[0].body)


class ChatTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_shop", verbosity=0)
        from django.contrib.auth import get_user_model
        cls.staff = get_user_model().objects.create_user("seller", "s@example.com", "Seller-pass-1", is_staff=True)

    def send(self, client, text="Чи є 42 розмір?", **extra):
        return client.post(reverse("chat_send"), {"text": text, **extra})

    def test_guest_conversation_roundtrip(self):
        p = Product.objects.first()
        r = self.send(self.client, product=p.pk)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["message"]["product"]["url"], p.get_absolute_url())
        # продавець відповідає
        from .models import ChatThread
        t = ChatThread.objects.get()
        seller = self.client_class()
        seller.force_login(self.staff)
        self.assertEqual(seller.post(reverse("seller_chat_send", args=[t.pk]), {"text": "Так, є!"}).status_code, 200)
        data = self.client.get(reverse("chat_messages") + "?after=0").json()
        self.assertEqual([m["seller"] for m in data["messages"]], [False, True])
        self.assertEqual(data["unread"], 1)
        data = self.client.get(reverse("chat_messages") + "?after=0&open=1").json()
        self.assertEqual(self.client.get(reverse("chat_messages") + "?after=2").json()["unread"], 0)

    def test_empty_and_long_messages(self):
        self.assertEqual(self.send(self.client, text="   ").status_code, 400)
        r = self.send(self.client, text="я" * 3000)
        self.assertEqual(len(r.json()["message"]["text"]), 1000)

    def test_rate_limit(self):
        codes = [self.send(self.client, text=f"m{i}").status_code for i in range(12)]
        self.assertEqual(codes.count(200), 10)
        self.assertEqual(codes[-1], 429)

    def test_threads_are_isolated(self):
        self.send(self.client)
        other = self.client_class()
        self.assertEqual(other.get(reverse("chat_messages")).json()["messages"], [])

    def test_guest_thread_moves_to_account_on_login(self):
        from django.contrib.auth import get_user_model
        from .models import ChatThread
        self.send(self.client)
        u = get_user_model().objects.create_user("c@example.com", "c@example.com", "Cust-pass-1234")
        self.client.force_login(u)
        self.assertEqual(len(self.client.get(reverse("chat_messages")).json()["messages"]), 1)
        self.assertEqual(ChatThread.objects.get().user, u)

    def test_seller_pages_staff_only(self):
        self.send(self.client)
        from .models import ChatThread
        t = ChatThread.objects.get()
        urls = [reverse("seller_chat"), reverse("seller_chat_thread", args=[t.pk]),
                reverse("seller_chat_messages", args=[t.pk])]
        for u in urls:
            self.assertEqual(self.client.get(u).status_code, 302)  # гість → вхід
        from django.contrib.auth import get_user_model
        u = get_user_model().objects.create_user("x@example.com", "x@example.com", "Cust-pass-1234")
        self.client.force_login(u)
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.post(reverse("seller_chat_send", args=[t.pk]), {"text": "hi"}).status_code, 403)

    def test_seller_read_marks_and_inbox(self):
        self.send(self.client)
        from .models import ChatThread
        t = ChatThread.objects.get()
        s = self.client_class()
        s.force_login(self.staff)
        self.assertContains(s.get(reverse("seller_chat")), "нових: 1")
        s.get(reverse("seller_chat_messages", args=[t.pk]))
        self.assertNotContains(s.get(reverse("seller_chat")), "нових:")

    def test_widget_and_ask_button_rendered(self):
        p = Product.objects.first()
        self.assertContains(self.client.get(p.get_absolute_url()), "data-chat-open")
        self.assertContains(self.client.get(reverse("index")), 'id="chat-widget"')
        self.assertContains(self.client.get(reverse("index")), "chat.js")

    def test_xss_text_is_stored_raw_and_returned_as_json(self):
        r = self.send(self.client, text="<script>alert(1)</script>")
        self.assertEqual(r.json()["message"]["text"], "<script>alert(1)</script>")
        from .models import ChatThread
        s = self.client_class()
        s.force_login(self.staff)
        self.assertNotContains(s.get(reverse("seller_chat")), "<script>alert(1)")


class VariantTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_shop", verbosity=0)
        cls.p = Product.objects.get(slug="podushka-comfort")
        cls.v40 = ProductVariant.objects.create(product=cls.p, size="40", color_name="Чорний", color_hex="#111111", stock=3)
        cls.v41 = ProductVariant.objects.create(product=cls.p, size="41", color_name="Чорний", color_hex="#111111", stock=0)
        cls.v42 = ProductVariant.objects.create(product=cls.p, size="42", color_name="Білий", color_hex="#ffffff", stock=5,
                                                price=999)
        cls.ajax = {"X-Requested-With": "XMLHttpRequest"}

    def add(self, variant=None, qty=1, **kw):
        data = {"quantity": qty}
        if variant is not None:
            data["variant"] = variant.pk
        return self.client.post(reverse("cart_add", args=[self.p.pk]), data, **kw)

    def test_must_choose_variant(self):
        r = self.add()
        self.assertRedirects(r, self.p.get_absolute_url(), fetch_redirect_response=False)
        self.assertEqual(self.add(headers=self.ajax).status_code, 400)
        self.assertEqual(self.client.get(reverse("cart")).context["items"], [])

    def test_out_of_stock_variant_rejected(self):
        self.assertEqual(self.add(self.v41, headers=self.ajax).status_code, 400)

    def test_variant_of_other_product_rejected(self):
        other = Product.objects.exclude(pk=self.p.pk).first()
        v = ProductVariant.objects.create(product=other, size="M", stock=9)
        self.assertEqual(self.add(v, headers=self.ajax).status_code, 400)

    def test_add_distinct_variants_and_prices(self):
        self.add(self.v40, 2)
        self.add(self.v42, 1)
        items = self.client.get(reverse("cart")).context["items"]
        self.assertEqual({i["label"] for i in items}, {"40 / Чорний", "42 / Білий"})
        self.assertEqual(sum(i["subtotal"] for i in items), 2 * self.p.price + 999)

    def test_quantity_capped_by_stock(self):
        self.add(self.v40, 10)
        self.add(self.v40, 10)
        item = self.client.get(reverse("cart")).context["items"][0]
        self.assertEqual(item["quantity"], 3)
        key = item["key"]
        self.client.post(reverse("cart_update", args=[key]), {"quantity": 50})
        self.assertEqual(self.client.get(reverse("cart")).context["items"][0]["quantity"], 3)

    def test_checkout_decrements_stock_and_saves_label(self):
        self.add(self.v40, 2)
        r = self.client.post(reverse("checkout"), {"name": "І", "phone": "1", "city": "К", "address": "А"})
        order = Order.objects.get()
        self.assertRedirects(r, reverse("order_success", args=[order.pk]))
        item = order.items.get()
        self.assertEqual((item.variant_label, item.variant_id), ("40 / Чорний", self.v40.pk))
        self.assertEqual(item.full_name, f"{self.p.name} (40 / Чорний)")
        self.v40.refresh_from_db()
        self.assertEqual(self.v40.stock, 1)

    def test_checkout_blocked_if_stock_vanished(self):
        self.add(self.v40, 3)
        ProductVariant.objects.filter(pk=self.v40.pk).update(stock=1)  # хтось інший купив
        r = self.client.post(reverse("checkout"), {"name": "І", "phone": "1", "city": "К", "address": "А"})
        # кошик обрізано до залишку: замовлення не оформлюється мовчки, покупець спершу бачить кошик
        self.assertRedirects(r, reverse("cart"))
        self.assertFalse(Order.objects.exists())
        self.client.post(reverse("checkout"), {"name": "І", "phone": "1", "city": "К", "address": "А"})
        order = Order.objects.get()
        self.assertEqual(order.items.get().quantity, 1)
        self.v40.refresh_from_db()
        self.assertEqual(self.v40.stock, 0)

    def test_checkout_race_out_of_stock_error(self):
        from unittest import mock
        self.add(self.v40, 2)
        real = ProductVariant.objects.select_for_update

        def stale(*a, **k):  # імітуємо: між показом кошика і блокуванням залишок зник
            ProductVariant.objects.filter(pk=self.v40.pk).update(stock=0)
            return real(*a, **k)
        with mock.patch.object(type(ProductVariant.objects), "select_for_update", side_effect=stale):
            r = self.client.post(reverse("checkout"), {"name": "І", "phone": "1", "city": "К", "address": "А"})
        self.assertRedirects(r, reverse("cart"), fetch_redirect_response=False)
        self.assertEqual(Order.objects.count(), 0)

    def test_cancel_returns_stock(self):
        self.add(self.v40, 2)
        self.client.post(reverse("checkout"), {"name": "І", "phone": "1", "city": "К", "address": "А"})
        order = Order.objects.get()
        self.v40.refresh_from_db()
        self.assertEqual(self.v40.stock, 1)
        order.status = Order.Status.CANCELED
        order.save()
        order.save()  # повторне збереження не повертає удруге
        self.v40.refresh_from_db()
        self.assertEqual(self.v40.stock, 3)

    def test_legacy_cart_key_for_product_with_variants_dropped(self):
        s = self.client.session
        s["cart"] = {str(self.p.pk): 2}
        s.save()
        self.assertEqual(self.client.get(reverse("cart")).context["items"], [])

    def test_pdp_and_card_render(self):
        page = self.client.get(self.p.get_absolute_url())
        self.assertContains(page, 'id="variants-data"')
        self.assertContains(page, "variants.js")
        card = self.client.get(reverse("catalog"))
        self.assertContains(card, f'<a class="add" href="{self.p.get_absolute_url()}">До кошика</a>')

    def test_product_all_sold_out(self):
        ProductVariant.objects.filter(product=self.p).update(stock=0)
        self.assertContains(self.client.get(reverse("catalog")), "Немає в наявності")

    def test_no_variants_product_unchanged(self):
        other = Product.objects.exclude(pk=self.p.pk).first()
        self.client.post(reverse("cart_add", args=[other.pk]), {"quantity": 2})
        self.assertEqual(self.client.get(reverse("cart")).context["items"][0]["quantity"], 2)

    def test_variant_validation(self):
        from django.core.exceptions import ValidationError
        with self.assertRaises(ValidationError):
            ProductVariant(product=self.p).clean()
        with self.assertRaises(ValidationError):
            ProductVariant(product=self.p, size="M", color_hex="red").clean()


class VariantColorTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_shop", verbosity=0)
        cls.p = Product.objects.first()

    def make(self, name, hex=""):
        return ProductVariant.objects.create(product=self.p, size=name[:3], color_name=name, color_hex=hex, stock=1)

    def test_hex_filled_from_name(self):
        self.assertEqual(self.make("Чорний").color_hex, "#1d1d1f")
        self.assertEqual(self.make("  БІЛИЙ ").color_hex, "#f5f5f5")

    def test_longer_name_wins_and_substring(self):
        from .colors import hex_for_name
        self.assertEqual(hex_for_name("Темно-синій"), "#1a2a5e")
        self.assertEqual(hex_for_name("Синій"), "#2f4fd8")
        self.assertEqual(hex_for_name("Чорний матовий"), "#1d1d1f")

    def test_explicit_hex_wins_and_unknown_stays_empty(self):
        self.assertEqual(self.make("Чорний", "#123456").color_hex, "#123456")
        self.assertEqual(self.make("Райдужний").color_hex, "")

    def test_admin_product_page_has_variants_and_picker_js(self):
        from django.contrib.auth import get_user_model
        admin = get_user_model().objects.create_superuser("adm", "a@e.com", "Adm-pass-12345")
        self.client.force_login(admin)
        page = self.client.get(reverse("admin:internet_store_product_change", args=[self.p.pk]))
        self.assertContains(page, "Варіанти товару")
        self.assertContains(page, "admin_variant_color.js")


class BulkVariantTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_shop", verbosity=0)
        cls.p = Product.objects.first()

    def test_parse_list(self):
        from .variants import parse_list
        self.assertEqual(parse_list(" 39, 40;41,\n 40 ,, "), ["39", "40", "41"])
        self.assertEqual(parse_list("Чорний, чорний, Білий"), ["Чорний", "Білий"])
        self.assertEqual(parse_list(""), [])

    def test_matrix_created_with_colors_and_skips_existing(self):
        from .variants import create_variants, parse_list
        ProductVariant.objects.create(product=self.p, size="40", color_name="Чорний", stock=7)
        made, skipped = create_variants(self.p, parse_list("39,40,41"), parse_list("Чорний,Білий"), 10)
        self.assertEqual((made, skipped), (5, 1))
        self.assertEqual(self.p.variants.count(), 6)
        self.assertEqual(self.p.variants.get(size="40", color_name="Чорний").stock, 7)  # існуючий не змінено
        self.assertEqual(self.p.variants.get(size="39", color_name="Білий").color_hex, "#f5f5f5")

    def test_only_sizes_or_only_colors(self):
        from .variants import create_variants
        self.assertEqual(create_variants(self.p, ["S", "M"], [], 3), (2, 0))
        self.assertEqual(create_variants(self.p, [], ["Червоний"], 3), (1, 0))

    def test_admin_save_creates_variants(self):
        from django.contrib.auth import get_user_model
        admin = get_user_model().objects.create_superuser("adm2", "a2@e.com", "Adm-pass-12345")
        self.client.force_login(admin)
        url = reverse("admin:internet_store_product_change", args=[self.p.pk])
        page = self.client.get(url)
        self.assertContains(page, "Швидко додати: розміри")
        form = page.context["adminform"].form
        data = {k: (v if v is not None else "") for k, v in form.initial.items() if k not in ("image",)}
        for fs in page.context["inline_admin_formsets"]:
            mf = fs.formset.management_form
            data.update({mf.add_prefix("TOTAL_FORMS"): 0, mf.add_prefix("INITIAL_FORMS"): 0,
                         mf.add_prefix("MIN_NUM_FORMS"): 0, mf.add_prefix("MAX_NUM_FORMS"): 1000})
        data.update({"category": self.p.category_id, "name": self.p.name, "slug": self.p.slug, "price": self.p.price,
                     "is_active": "on", "bulk_sizes": "40, 41", "bulk_colors": "Чорний, Білий", "bulk_stock": "4"})
        for k in ("old_price", "color", "emoji", "description", "reviews_count"):
            data.setdefault(k, form.initial.get(k) or "")
        data["reviews_count"] = self.p.reviews_count
        r = self.client.post(url, data)
        self.assertEqual(r.status_code, 302, getattr(r, "context", None) and r.context["adminform"].form.errors)
        self.assertEqual(self.p.variants.count(), 4)
        self.assertEqual(set(self.p.variants.values_list("stock", flat=True)), {4})


class ColorPhotoTests(TestCase):
    def setUp(self):
        from io import BytesIO

        from django.core.files.uploadedfile import SimpleUploadedFile
        from PIL import Image

        from .models import Category
        self._made = []
        cat = Category.objects.create(name="Колір", slug="color-photos")
        self.p = Product.objects.create(category=cat, name="Кросівки К", slug="color-photos", price=10)
        ProductVariant.objects.create(product=self.p, size="40", color_name="Чорний", stock=1)
        ProductVariant.objects.create(product=self.p, size="40", color_name="Червоний", stock=1)

        def photo(color, shade):
            buf = BytesIO()
            Image.new("RGB", (20, 20), shade).save(buf, format="PNG")
            img = ProductImage.objects.create(
                product=self.p, color=color,
                image=SimpleUploadedFile(f"{shade}.png", buf.getvalue(), content_type="image/png"))
            self._made.append(img)
            return img
        self.neutral = photo("", "black")
        self.red1, self.red2 = photo("червоний", "red"), photo("Червоний", "darkred")  # регістр не важливий
        self.orphan = photo("Рожевий", "pink")  # кольору немає у варіантах

    def tearDown(self):
        self.p.delete()

    def test_neutral_gallery_excludes_color_photos(self):
        ctx = self.client.get(self.p.get_absolute_url()).context
        self.assertEqual(ctx["gallery"], [self.neutral.image.url])
        self.assertEqual(ctx["gallery_colors"], {"Червоний": [self.red1.image.url, self.red2.image.url]})
        self.assertNotIn(self.orphan.image.url, ctx["gallery"] + sum(ctx["gallery_colors"].values(), []))

    def test_color_photos_not_in_initial_html_gallery(self):
        html = self.client.get(self.p.get_absolute_url()).content.decode()
        self.assertEqual(html.count("data-gallery-thumb data-src="), 1)  # у смузі лише нейтральне фото
        self.assertIn('id="gallery-colors"', html)

    def test_only_color_photos_product_has_hidden_main(self):
        self.neutral.delete()  # саме через екземпляр: так видаляється і файл
        html = self.client.get(self.p.get_absolute_url()).content.decode()
        self.assertIn("data-gallery-emoji", html)
        self.assertRegex(html, r"<img hidden[^>]*data-gallery-main")

    def test_admin_inline_offers_variant_colors(self):
        from django.contrib.auth import get_user_model
        admin = get_user_model().objects.create_superuser("adm3", "a3@e.com", "Adm-pass-12345")
        self.client.force_login(admin)
        page = self.client.get(reverse("admin:internet_store_product_change", args=[self.p.pk]))
        self.assertContains(page, "Для всіх (нейтральне)")
        self.assertContains(page, '<option value="Червоний"')
        self.assertContains(page, "такого кольору вже немає")  # «Рожевий» позначено як застарілий


class FavoriteTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_shop", verbosity=0)
        cls.p1, cls.p2 = Product.objects.all()[:2]

    def toggle(self, client, product, **kw):
        return client.post(reverse("favorite_toggle", args=[product.pk]), **kw)

    def test_guest_toggle_ajax_and_page(self):
        r = self.toggle(self.client, self.p1, headers={"X-Requested-With": "XMLHttpRequest"})
        self.assertEqual(r.json(), {"active": True, "count": 1})
        page = self.client.get(reverse("favorites"))
        self.assertContains(page, self.p1.name)
        r = self.toggle(self.client, self.p1, headers={"X-Requested-With": "XMLHttpRequest"})
        self.assertEqual(r.json(), {"active": False, "count": 0})
        self.assertContains(self.client.get(reverse("favorites")), "Тут поки порожньо")

    def test_non_ajax_redirects_back(self):
        r = self.client.post(reverse("favorite_toggle", args=[self.p1.pk]), {"next": "/catalog/"})
        self.assertRedirects(r, "/catalog/", fetch_redirect_response=False)
        r = self.client.post(reverse("favorite_toggle", args=[self.p1.pk]), {"next": "https://evil.com/"})
        self.assertRedirects(r, reverse("favorites"), fetch_redirect_response=False)

    def test_get_not_allowed_and_inactive_404(self):
        self.assertEqual(self.client.get(reverse("favorite_toggle", args=[self.p1.pk])).status_code, 405)
        Product.objects.filter(pk=self.p1.pk).update(is_active=False)
        self.assertEqual(self.toggle(self.client, self.p1).status_code, 404)

    def test_inactive_product_hidden_from_page_and_count(self):
        self.toggle(self.client, self.p1)
        self.toggle(self.client, self.p2)
        Product.objects.filter(pk=self.p1.pk).update(is_active=False)
        ctx = self.client.get(reverse("favorites")).context
        self.assertEqual([p.pk for p in ctx["products"]], [self.p2.pk])
        self.assertEqual(ctx["fav_count"], 1)

    def test_newest_first(self):
        self.toggle(self.client, self.p1)
        self.toggle(self.client, self.p2)
        self.assertEqual([p.pk for p in self.client.get(reverse("favorites")).context["products"]],
                         [self.p2.pk, self.p1.pk])

    def test_hearts_rendered_on_cards_and_pdp(self):
        self.toggle(self.client, self.p1)
        html = self.client.get(reverse("catalog")).content.decode()
        self.assertIn(f'data-fav="{self.p1.pk}"', html)
        self.assertIn('class="fav-btn on"', html)
        pdp = self.client.get(self.p1.get_absolute_url()).content.decode()
        self.assertIn("В обраному", pdp)
        self.assertIn('data-fav-count>1<', self.client.get(reverse("index")).content.decode().replace(" ", ""))

    def test_user_favorites_persist_in_db(self):
        from django.contrib.auth import get_user_model

        from .models import Favorite
        u = get_user_model().objects.create_user("f@example.com", "f@example.com", "Fav-pass-12345")
        self.client.force_login(u)
        self.toggle(self.client, self.p1)
        self.assertTrue(Favorite.objects.filter(user=u, product=self.p1).exists())
        other = self.client_class()
        self.assertNotContains(other.get(reverse("favorites")), self.p1.name)  # інші не бачать
        self.toggle(self.client, self.p1)
        self.assertFalse(Favorite.objects.filter(user=u).exists())

    def test_guest_favorites_merge_on_login_and_register(self):
        from django.contrib.auth import get_user_model

        from .models import Favorite
        self.toggle(self.client, self.p1)
        self.toggle(self.client, self.p2)
        u = get_user_model().objects.create_user("m@example.com", "m@example.com", "Merge-pass-12345")
        Favorite.objects.create(user=u, product=self.p1)  # вже було в акаунті: дубля не буде
        r = self.client.post(reverse("login"), {"username": "m@example.com", "password": "Merge-pass-12345"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(Favorite.objects.filter(user=u).count(), 2)
        self.assertNotIn("favorites", self.client.session)
        # реєстрація теж зливає
        c = self.client_class()
        self.toggle(c, self.p2)
        register_and_verify(c, last_name="Н", first_name="Н", email="new@example.com",
                            password1="Str0ng-pass-91", password2="Str0ng-pass-91")
        self.assertEqual(Favorite.objects.filter(user__email="new@example.com", product=self.p2).count(), 1)

    def test_account_nav_link_and_empty_state_link(self):
        from django.contrib.auth import get_user_model
        u = get_user_model().objects.create_user("n@example.com", "n@example.com", "Nav-pass-12345")
        self.client.force_login(u)
        self.assertContains(self.client.get(reverse("account")), reverse("favorites"))


class RecentlyViewedTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_shop", verbosity=0)
        cls.products = list(Product.objects.all()[:4])

    def view(self, p):
        return self.client.get(p.get_absolute_url())

    def recent_pks(self, response):
        return [p.pk for p in response.context["recent"]]

    def test_empty_history_shows_nothing(self):
        r = self.client.get(reverse("index"))
        self.assertEqual(r.context["recent"], [])
        self.assertNotContains(r, "Нещодавно переглянуті")

    def test_records_newest_first_and_dedupes(self):
        a, b, c = self.products[:3]
        self.view(a); self.view(b); self.view(c); self.view(a)
        self.assertEqual(self.recent_pks(self.client.get(reverse("index"))), [a.pk, c.pk, b.pk])

    def test_current_product_excluded_on_its_own_page(self):
        a, b = self.products[:2]
        self.view(a)
        r = self.view(b)
        self.assertEqual(self.recent_pks(r), [a.pk])
        self.assertContains(r, "Нещодавно переглянуті")
        self.assertEqual(self.recent_pks(self.view(a)), [b.pk])

    def test_first_view_has_no_block_on_pdp(self):
        self.assertNotContains(self.view(self.products[0]), "Нещодавно переглянуті")

    def test_inactive_hidden_and_cap_stored(self):
        a, b = self.products[:2]
        self.view(a); self.view(b)
        Product.objects.filter(pk=a.pk).update(is_active=False)
        self.assertEqual(self.recent_pks(self.client.get(reverse("index"))), [b.pk])
        from .recent import MAX_STORED, remember
        from django.test import RequestFactory
        from django.contrib.sessions.backends.db import SessionStore
        req = RequestFactory().get("/")
        req.session = SessionStore()
        for i in range(1, 40):
            remember(req, Product(pk=i))
        self.assertEqual(len(req.session["recent"]), MAX_STORED)
        self.assertEqual(req.session["recent"][0], 39)

    def test_clear_and_safe_redirect(self):
        a, b = self.products[:2]
        self.view(a); self.view(b)
        r = self.client.post(reverse("recent_clear"), {"next": "/catalog/"})
        self.assertRedirects(r, "/catalog/", fetch_redirect_response=False)
        self.assertEqual(self.client.get(reverse("index")).context["recent"], [])
        r = self.client.post(reverse("recent_clear"), {"next": "https://evil.com/"})
        self.assertRedirects(r, reverse("index"), fetch_redirect_response=False)
        self.assertEqual(self.client.get(reverse("recent_clear")).status_code, 405)

    def test_history_is_per_visitor_and_survives_login(self):
        from django.contrib.auth import get_user_model
        a = self.products[0]
        self.view(a)
        self.assertEqual(self.client_class().get(reverse("index")).context["recent"], [])
        u = get_user_model().objects.create_user("r@example.com", "r@example.com", "Rec-pass-12345")
        self.client.force_login(u)
        self.assertEqual(self.recent_pks(self.client.get(reverse("index"))), [a.pk])

    def test_limit_six_on_page(self):
        from .models import Category
        cat = Category.objects.first()
        extra = [Product.objects.create(category=cat, name=f"Т{i}", slug=f"t-{i}", price=1) for i in range(8)]
        for p in extra:
            self.view(p)
        self.assertEqual(len(self.client.get(reverse("index")).context["recent"]), 6)


class LiveSearchTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        from .models import Category
        cat = Category.objects.create(name="Взуття", slug="vzuttya")
        other = Category.objects.create(name="Дім", slug="dim")
        mk = lambda name, slug, c=cat, **kw: Product.objects.create(category=c, name=name, slug=slug, price=kw.pop("price", 100), **kw)
        cls.runner = mk("Кросівки Runner", "runner", description="Легкі для бігу")
        cls.nike = mk("Nike Кросівки Air", "nike", price=200, old_price=300)
        cls.boots = mk("Черевики зимові", "boots", description="Теплі, як кросівки взимку")
        cls.blanket = mk("Ковдра «Літо»", "blanket", c=other)
        cls.hidden = mk("Кросівки приховані", "hidden", is_active=False)

    def get(self, q):
        return self.client.get(reverse("search_suggest"), {"q": q}).json()

    def names(self, q):
        return [r["name"] for r in self.get(q)["results"]]

    def test_too_short_returns_nothing(self):
        self.assertEqual(self.get("к"), {"q": "к", "total": 0, "results": []})
        self.assertEqual(self.get("  "), {"q": "", "total": 0, "results": []})

    def test_case_insensitive_cyrillic_and_inactive_excluded(self):
        self.assertEqual(set(self.names("КРОСІВКИ")), {"Кросівки Runner", "Nike Кросівки Air", "Черевики зимові"})
        self.assertNotIn("Кросівки приховані", self.names("кросівки"))

    def test_ranking_prefix_first_then_name_then_description(self):
        self.assertEqual(self.names("кросівки"), ["Кросівки Runner", "Nike Кросівки Air", "Черевики зимові"])

    def test_all_words_must_match_and_category_counts(self):
        self.assertEqual(self.names("кросівки runner"), ["Кросівки Runner"])
        self.assertEqual(self.names("взуття nike"), ["Nike Кросівки Air"])  # слово з назви категорії
        self.assertEqual(self.names("кросівки qwerty"), [])

    def test_quotes_and_prefix_of_inner_word(self):
        self.assertEqual(self.names("літо"), ["Ковдра «Літо»"])

    def test_limit_and_total(self):
        from .models import Category
        cat = Category.objects.get(slug="vzuttya")
        for i in range(10):
            Product.objects.create(category=cat, name=f"Сандалі {i}", slug=f"sandali-{i}", price=1)
        data = self.get("сандалі")
        self.assertEqual((len(data["results"]), data["total"]), (6, 10))

    def test_payload_fields(self):
        r = self.get("nike")["results"][0]
        self.assertEqual(r["url"], self.nike.get_absolute_url())
        self.assertEqual((r["price"], r["old_price"]), ("200 ₴", "300 ₴"))
        self.assertEqual((r["category"], r["in_stock"]), ("Взуття", True))

    def test_out_of_stock_flag_and_sorted_after_in_stock(self):
        sold = Product.objects.create(category=self.runner.category, name="Сандалі Z", slug="sz", price=1)
        ProductVariant.objects.create(product=sold, size="40", stock=0)
        Product.objects.create(category=self.runner.category, name="Сандалі Y", slug="sy", price=1)
        res = self.get("сандалі")["results"]
        self.assertEqual([r["name"] for r in res], ["Сандалі Y", "Сандалі Z"])
        self.assertFalse(res[1]["in_stock"])

    def test_catalog_uses_same_search(self):
        page = self.client.get(reverse("catalog"), {"q": "кросівки runner"})
        self.assertEqual([p.name for p in page.context["page"]], ["Кросівки Runner"])
        page = self.client.get(reverse("catalog"), {"q": "ковдра літо"})
        self.assertEqual([p.name for p in page.context["page"]], ["Ковдра «Літо»"])

    def test_get_only_and_header_wired(self):
        self.assertEqual(self.client.post(reverse("search_suggest")).status_code, 405)
        html = self.client.get(reverse("index")).content.decode()
        self.assertIn('data-suggest-url="/search/suggest/"', html)
        self.assertIn("search.js", html)

    def test_very_long_query_is_safe(self):
        self.assertEqual(self.client.get(reverse("search_suggest"), {"q": "я" * 5000}).status_code, 200)

    def test_orm_branch_used_for_postgres(self):
        """Гілка для PostgreSQL (icontains). Перевіряємо на ASCII-запитах, бо SQLite для кирилиці регістр не ігнорує."""
        from unittest import mock

        from .search import search_products
        with mock.patch("internet_store.search.connection") as conn:
            conn.vendor = "postgresql"
            qs = search_products(Product.objects.filter(is_active=True), "nike air")
            self.assertEqual([p.name for p in qs], ["Nike Кросівки Air"])
            self.assertEqual(search_products(Product.objects.all(), "nike zzz").count(), 0)


class NovaPoshtaTests(TestCase):
    CITIES = [{"Addresses": [
        {"DeliveryCity": "ref-kyiv", "MainDescription": "Київ", "Present": "м. Київ, Київська обл.", "Warehouses": 300},
        {"DeliveryCity": "ref-empty", "MainDescription": "Село", "Present": "с. Село", "Warehouses": 0},
    ]}]
    WH = [{"Ref": "w1", "Number": "5", "Description": "Відділення №5: вул. Хрещатик, 1"}, {"Ref": "", "Description": ""}]

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        call_command("seed_shop", verbosity=0)
        self.p = Product.objects.filter(variants__isnull=True).first()

    def test_disabled_without_key(self):
        with self.settings(NOVA_POSHTA_API_KEY=""):
            self.assertEqual(self.client.get("/np/cities/?q=Київ").status_code, 404)
            self.client.post("/cart/add/%d/" % self.p.pk)
            self.assertNotContains(self.client.get("/checkout/"), "data-np-cities")

    def test_cities_filter_and_cache(self):
        from unittest import mock
        from . import novaposhta
        with self.settings(NOVA_POSHTA_API_KEY="k"), mock.patch.object(novaposhta, "_call", return_value=self.CITIES) as m:
            r = self.client.get("/np/cities/?q=Київ").json()
            self.assertEqual([c["ref"] for c in r["results"]], ["ref-kyiv"])
            self.client.get("/np/cities/?q=київ")
            self.assertEqual(m.call_count, 1)  # другий запит з кешу
            self.assertEqual(self.client.get("/np/cities/?q=К").json()["results"], [])

    def test_warehouses(self):
        from unittest import mock
        from . import novaposhta
        with self.settings(NOVA_POSHTA_API_KEY="k"), mock.patch.object(novaposhta, "_call", return_value=self.WH) as m:
            r = self.client.get("/np/warehouses/?city=ref-kyiv&q=5").json()
            self.assertEqual(len(r["results"]), 1)
            self.assertEqual(r["results"][0]["number"], "5")
            self.assertEqual(m.call_args[0][2]["CityRef"], "ref-kyiv")
            self.assertEqual(self.client.get("/np/warehouses/").json()["results"], [])

    def test_api_error_is_503(self):
        from unittest import mock
        from . import novaposhta
        with self.settings(NOVA_POSHTA_API_KEY="k"), mock.patch.object(novaposhta, "_call", side_effect=novaposhta.NovaPoshtaError("x")):
            self.assertEqual(self.client.get("/np/cities/?q=Київ").status_code, 503)

    def test_call_parses_api_failure(self):
        from unittest import mock
        from . import novaposhta
        fake = mock.MagicMock()
        fake.__enter__.return_value.read.return_value = b'{"success": false, "errors": ["API key is invalid"]}'
        with self.settings(NOVA_POSHTA_API_KEY="bad"), mock.patch("urllib.request.urlopen", return_value=fake):
            with self.assertRaises(novaposhta.NovaPoshtaError):
                novaposhta._call("Address", "getCities", {})

    def test_checkout_has_picker_when_enabled(self):
        with self.settings(NOVA_POSHTA_API_KEY="k"):
            self.client.post("/cart/add/%d/" % self.p.pk)
            self.assertContains(self.client.get("/checkout/"), "data-np-cities")


class NovaPoshtaProfileTests(TestCase):
    def test_profile_has_picker_when_enabled(self):
        from django.contrib.auth.models import User
        User.objects.create_user("u", "u@x.com", "pw12345678")
        self.client.login(username="u", password="pw12345678")
        with self.settings(NOVA_POSHTA_API_KEY="k"):
            self.assertContains(self.client.get("/account/"), "data-np-cities")
        with self.settings(NOVA_POSHTA_API_KEY=""):
            self.assertNotContains(self.client.get("/account/"), "data-np-cities")


class ReviewPhotoTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_shop", verbosity=0)
        cls.product = Product.objects.filter(is_active=True).first()

    def tearDown(self):
        for ph in ReviewPhoto.objects.all():
            ph.delete()

    @staticmethod
    def img(name="a.png", size=(40, 30), color="red", fmt="PNG"):
        from io import BytesIO
        from PIL import Image
        from django.core.files.uploadedfile import SimpleUploadedFile
        b = BytesIO(); Image.new("RGB", size, color).save(b, fmt)
        return SimpleUploadedFile(name, b.getvalue(), content_type="image/" + fmt.lower())

    def post(self, files, **extra):
        data = {"name": "Оля", "rating": "5", "text": "Дуже гарні", "photos": files}
        data.update(extra)
        return self.client.post(self.product.get_absolute_url(), data)

    def test_photos_saved_as_webp_and_hidden_until_approved(self):
        r = self.post([self.img(), self.img("b.png", color="blue")])
        self.assertEqual(r.status_code, 302)
        self.assertIn("reviewed=photos", r["Location"])
        review = Review.objects.latest("pk")
        photos = list(review.photos.all())
        self.assertEqual(len(photos), 2)
        self.assertTrue(all(p.image.name.endswith(".webp") and not p.is_approved for p in photos))
        page = self.client.get(self.product.get_absolute_url())
        self.assertContains(page, "Дуже гарні")
        self.assertNotContains(page, photos[0].image.url)
        photos[0].is_approved = True
        photos[0].save()
        page = self.client.get(self.product.get_absolute_url())
        self.assertContains(page, photos[0].image.url)
        self.assertNotContains(page, photos[1].image.url)

    def test_review_without_photos_still_works(self):
        r = self.post([])
        self.assertIn("reviewed=1", r["Location"])
        self.assertEqual(ReviewPhoto.objects.count(), 0)

    def test_too_many_photos(self):
        before = Review.objects.count()
        r = self.post([self.img(f"{i}.png") for i in range(5)])
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "не більше 4")
        self.assertEqual(Review.objects.count(), before)

    def test_non_image_rejected(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        before = Review.objects.count()
        r = self.post([SimpleUploadedFile("x.png", b"not an image", content_type="image/png")])
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "не є зображенням")
        self.assertEqual(Review.objects.count(), before)

    def test_deleting_review_removes_files(self):
        self.post([self.img()])
        review = Review.objects.latest("pk")
        ph = review.photos.get()
        storage, name = ph.image.storage, ph.image.name
        self.assertTrue(storage.exists(name))
        review.delete()
        self.assertFalse(storage.exists(name))

    def test_admin_approve_action(self):
        from django.contrib.auth.models import User
        User.objects.create_superuser("adm", "a@x.com", "pw12345678")
        self.client.login(username="adm", password="pw12345678")
        self.post([self.img()])
        review = Review.objects.latest("pk")
        r = self.client.post("/admin/internet_store/review/", {"action": "approve_photos", "_selected_action": [review.pk]}, follow=True)
        self.assertEqual(r.status_code, 200)
        self.assertTrue(review.photos.get().is_approved)
        self.assertEqual(self.client.get(f"/admin/internet_store/review/{review.pk}/change/").status_code, 200)


LQ = dict(LIQPAY_PUBLIC_KEY="pub", LIQPAY_PRIVATE_KEY="priv", LIQPAY_SANDBOX=False, LIQPAY_PAYTYPES="")


class OnlinePaymentTests(TestCase):
    def setUp(self):
        call_command("seed_shop", verbosity=0)
        self.p = Product.objects.filter(variants__isnull=True).first()

    def _checkout(self, method="online"):
        self.client.post(reverse("cart_add", args=[self.p.pk]), {"quantity": 1})
        data = {"name": "Іван", "phone": "+380501112233", "city": "Київ", "address": "НП №1"}
        if method:
            data["payment_method"] = method
        return self.client.post(reverse("checkout"), data)

    def _callback(self, order, status="success", amount=None, currency="UAH", signature=None, order_id=None):
        from . import payments
        payload = {"order_id": order_id or f"{order.pk}-1700000000", "status": status, "currency": currency,
                   "amount": float(amount if amount is not None else order.total), "payment_id": 1}
        data = payments.encode(payload)
        return self.client.post(reverse("liqpay_callback"), {"data": data, "signature": signature or payments.sign(data)})

    @override_settings(LIQPAY_PUBLIC_KEY="", LIQPAY_PRIVATE_KEY="")
    def test_disabled_without_keys_hides_payment_choice(self):
        self.client.post(reverse("cart_add", args=[self.p.pk]), {"quantity": 1})
        r = self.client.get(reverse("checkout"))
        self.assertNotContains(r, "payment_method")
        self._checkout(method="online")  # приховане поле ігнорується
        self.assertEqual(Order.objects.get().payment_method, Order.PaymentMethod.COD)

    @override_settings(**LQ)
    def test_checkout_offers_online_and_redirects_to_pay(self):
        self.client.post(reverse("cart_add", args=[self.p.pk]), {"quantity": 1})
        self.assertContains(self.client.get(reverse("checkout")), "payment_method")
        r = self._checkout("online")
        order = Order.objects.get()
        self.assertRedirects(r, reverse("order_pay", args=[order.pk]))

    @override_settings(**LQ)
    def test_cod_still_works_when_online_enabled(self):
        r = self._checkout("cod")
        order = Order.objects.get()
        self.assertRedirects(r, reverse("order_success", args=[order.pk]))
        self.assertEqual(order.payment_status, Order.PaymentStatus.UNPAID)

    @override_settings(**LQ)
    def test_pay_page_has_signed_form(self):
        from . import payments
        self._checkout("online")
        order = Order.objects.get()
        r = self.client.get(reverse("order_pay", args=[order.pk]))
        self.assertContains(r, payments.PAY_URL)
        self.assertContains(r, 'name="data"')
        self.assertContains(r, 'name="signature"')
        order.refresh_from_db()
        self.assertEqual(order.payment_status, Order.PaymentStatus.PENDING)

    @override_settings(**LQ)
    def test_pay_page_only_for_own_session(self):
        self._checkout("online")
        order = Order.objects.get()
        from django.test import Client
        self.assertRedirects(Client().get(reverse("order_pay", args=[order.pk])), reverse("index"))

    @override_settings(**{**LQ, "LIQPAY_SANDBOX": True, "LIQPAY_PAYTYPES": "card,gpay"})
    def test_form_data_and_signature_match_liqpay_scheme(self):
        import base64, hashlib, json
        from . import payments
        self._checkout("online")
        order = Order.objects.get()
        fields = dict(payments.build_form(order, "https://x/r", "https://x/s"))
        self.assertEqual(
            fields["signature"], base64.b64encode(hashlib.sha1(("priv" + fields["data"] + "priv").encode()).digest()).decode())
        params = json.loads(base64.b64decode(fields["data"]))
        self.assertEqual(params["public_key"], "pub")
        self.assertEqual(params["action"], "pay")
        self.assertEqual(params["currency"], "UAH")
        self.assertEqual(params["amount"], float(order.total))
        self.assertEqual(params["sandbox"], 1)
        self.assertEqual(params["paytypes"], "card,gpay")
        self.assertTrue(params["order_id"].startswith(f"{order.pk}-"))
        self.assertEqual(params["server_url"], "https://x/s")
        self.assertNotIn("priv", fields["data"])

    @override_settings(**LQ)
    def test_valid_callback_marks_paid_and_is_idempotent(self):
        self._checkout("online")
        order = Order.objects.get()
        for _ in range(2):
            self.assertEqual(self._callback(order).status_code, 200)
        order.refresh_from_db()
        self.assertEqual(order.payment_status, Order.PaymentStatus.PAID)
        self.assertIsNotNone(order.paid_at)

    @override_settings(**LQ)
    def test_bad_signature_rejected(self):
        self._checkout("online")
        order = Order.objects.get()
        self.assertEqual(self._callback(order, signature="AAAA").status_code, 400)
        order.refresh_from_db()
        self.assertNotEqual(order.payment_status, Order.PaymentStatus.PAID)

    @override_settings(**LQ)
    def test_wrong_amount_or_currency_rejected(self):
        self._checkout("online")
        order = Order.objects.get()
        self.assertEqual(self._callback(order, amount=1).status_code, 400)
        self.assertEqual(self._callback(order, currency="USD").status_code, 400)
        order.refresh_from_db()
        self.assertNotEqual(order.payment_status, Order.PaymentStatus.PAID)

    @override_settings(**LQ)
    def test_sandbox_status_counts_only_in_sandbox_mode(self):
        self._checkout("online")
        order = Order.objects.get()
        self._callback(order, status="sandbox")
        order.refresh_from_db()
        self.assertNotEqual(order.payment_status, Order.PaymentStatus.PAID)
        with override_settings(LIQPAY_SANDBOX=True):
            self._callback(order, status="sandbox")
        order.refresh_from_db()
        self.assertEqual(order.payment_status, Order.PaymentStatus.PAID)

    @override_settings(**LQ)
    def test_failure_marks_failed_but_paid_is_never_downgraded(self):
        self._checkout("online")
        order = Order.objects.get()
        self._callback(order, status="failure")
        order.refresh_from_db()
        self.assertEqual(order.payment_status, Order.PaymentStatus.FAILED)
        self._callback(order, status="success")
        self._callback(order, status="failure")
        order.refresh_from_db()
        self.assertEqual(order.payment_status, Order.PaymentStatus.PAID)

    @override_settings(**LQ)
    def test_intermediate_status_changes_nothing(self):
        self._checkout("online")
        order = Order.objects.get()
        self.assertEqual(self._callback(order, status="processing").status_code, 200)
        order.refresh_from_db()
        self.assertNotEqual(order.payment_status, Order.PaymentStatus.PAID)

    @override_settings(**LQ)
    def test_callback_for_cod_order_rejected(self):
        self._checkout("cod")
        order = Order.objects.get()
        self.assertEqual(self._callback(order).status_code, 400)

    @override_settings(**LQ)
    def test_callback_requires_post(self):
        self.assertEqual(self.client.get(reverse("liqpay_callback")).status_code, 405)

    @override_settings(**LQ)
    def test_return_url_does_not_mark_paid(self):
        self._checkout("online")
        order = Order.objects.get()
        r = self.client.post(reverse("order_return", args=[order.pk]))  # без CSRF-токена: LiqPay може слати POST
        self.assertRedirects(r, reverse("order_success", args=[order.pk]))
        order.refresh_from_db()
        self.assertNotEqual(order.payment_status, Order.PaymentStatus.PAID)

    @override_settings(**LQ)
    def test_cancel_unpaid_returns_stock_and_keeps_paid(self):
        from datetime import timedelta
        from django.utils import timezone
        v = ProductVariant.objects.create(product=self.p, size="40", color_name="Чорний", color_hex="#111111", stock=3)
        before = v.stock
        self.client.post(reverse("cart_add", args=[self.p.pk]), {"quantity": 1, "variant": v.pk})
        self.client.post(reverse("checkout"), {"name": "І", "phone": "+380501112233", "city": "К",
                                               "address": "А", "payment_method": "online"})
        unpaid = Order.objects.get()
        v.refresh_from_db()
        self.assertEqual(v.stock, before - 1)
        paid = Order.objects.create(name="П", phone="1", city="К", address="А", total=10,
                                    payment_method="online", payment_status="paid")
        Order.objects.filter(pk__in=[unpaid.pk, paid.pk]).update(created=timezone.now() - timedelta(hours=2))
        call_command("cancel_unpaid_orders", minutes=30, verbosity=0)
        unpaid.refresh_from_db(); paid.refresh_from_db(); v.refresh_from_db()
        self.assertEqual(unpaid.status, Order.Status.CANCELED)
        self.assertEqual(paid.status, Order.Status.NEW)
        self.assertEqual(v.stock, before)


class PaymentAdminTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model
        call_command("seed_shop", verbosity=0)
        self.admin = get_user_model().objects.create_superuser("root", "root@example.com", "pass12345")
        self.client.force_login(self.admin)
        self.order = Order.objects.create(name="І", phone="1", city="К", address="А", total=100,
                                          payment_method="online")

    def _cb(self, status="success", payment_id=777):
        from . import payments
        data = payments.encode({"order_id": f"{self.order.pk}-1", "status": status, "currency": "UAH",
                                "amount": 100.0, "payment_id": payment_id, "sender_card_mask2": "41****1111"})
        return self.client.post(reverse("liqpay_callback"), {"data": data, "signature": payments.sign(data)})

    @override_settings(**LQ)
    def test_callback_is_logged_once_per_event(self):
        from .models import Payment
        self._cb(); self._cb()  # повтор не дублює
        self._cb(status="failure")  # інша подія — окремий запис
        self.assertEqual(Payment.objects.filter(order=self.order).count(), 2)
        pay = Payment.objects.get(status="success")
        self.assertEqual((pay.external_id, str(pay.amount), pay.currency), ("777", "100.00", "UAH"))
        self.assertEqual(pay.payload["sender_card_mask2"], "41****1111")

    @override_settings(**LQ)
    def test_mismatched_amount_is_still_logged_but_not_paid(self):
        from . import payments
        from .models import Payment
        data = payments.encode({"order_id": f"{self.order.pk}-1", "status": "success", "currency": "UAH", "amount": 1.0})
        r = self.client.post(reverse("liqpay_callback"), {"data": data, "signature": payments.sign(data)})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(Payment.objects.get().amount, 1)
        self.order.refresh_from_db()
        self.assertNotEqual(self.order.payment_status, "paid")

    @override_settings(**LQ)
    def test_admin_pages_load_and_log_is_read_only(self):
        self._cb()
        self.assertContains(self.client.get(reverse("admin:internet_store_payment_changelist")), "777")
        from .models import Payment
        pay = Payment.objects.get()
        self.assertEqual(self.client.get(reverse("admin:internet_store_payment_change", args=[pay.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("admin:internet_store_payment_add")).status_code, 403)
        self.assertEqual(self.client.get(reverse("admin:internet_store_payment_delete", args=[pay.pk])).status_code, 403)
        r = self.client.get(reverse("admin:internet_store_order_change", args=[self.order.pk]))
        self.assertContains(r, "777")


class OrderCancelTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model
        call_command("seed_shop", verbosity=0)
        self.product = Product.objects.filter(variants__isnull=True).first()
        self.variant = ProductVariant.objects.create(
            product=self.product, size="40", color_name="Чорний", color_hex="#111111", stock=5)
        self.User = get_user_model()

    def _order(self, **kw):
        return Order.objects.create(name="І", phone="1", city="К", address="А", total=100, **kw)

    def _place_guest_order(self):
        self.client.post(reverse("cart_add", args=[self.product.pk]), {"quantity": 2, "variant": self.variant.pk})
        self.client.post(reverse("checkout"), {"name": "І", "phone": "+380501112233", "city": "К", "address": "А"})
        return Order.objects.latest("id")

    def test_guest_cancels_own_order_and_stock_returns(self):
        order = self._place_guest_order()
        self.variant.refresh_from_db()
        self.assertEqual(self.variant.stock, 3)
        r = self.client.post(reverse("order_cancel", args=[order.pk]))
        self.assertRedirects(r, reverse("order_success", args=[order.pk]))
        order.refresh_from_db(); self.variant.refresh_from_db()
        self.assertEqual(order.status, Order.Status.CANCELED)
        self.assertEqual(self.variant.stock, 5)

    def test_double_cancel_does_not_return_stock_twice(self):
        order = self._place_guest_order()
        self.client.post(reverse("order_cancel", args=[order.pk]))
        self.client.post(reverse("order_cancel", args=[order.pk]))
        self.variant.refresh_from_db()
        self.assertEqual(self.variant.stock, 5)

    def test_cannot_cancel_someone_elses_order(self):
        order = self._order()
        self.assertEqual(self.client.post(reverse("order_cancel", args=[order.pk])).status_code, 404)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.NEW)

    def test_user_cancels_from_account_but_not_other_users_order(self):
        me = self.User.objects.create_user("me", "me@example.com", "pass12345")
        other = self.User.objects.create_user("ot", "ot@example.com", "pass12345")
        mine, theirs = self._order(user=me), self._order(user=other)
        self.client.force_login(me)
        self.assertRedirects(self.client.post(reverse("order_cancel", args=[mine.pk])),
                             reverse("account_order", args=[mine.pk]))
        self.assertEqual(self.client.post(reverse("order_cancel", args=[theirs.pk])).status_code, 404)
        mine.refresh_from_db(); theirs.refresh_from_db()
        self.assertEqual(mine.status, Order.Status.CANCELED)
        self.assertEqual(theirs.status, Order.Status.NEW)

    def test_paid_and_in_progress_orders_cannot_be_cancelled_by_customer(self):
        me = self.User.objects.create_user("me", "me@example.com", "pass12345")
        self.client.force_login(me)
        paid = self._order(user=me, payment_method="online", payment_status="paid")
        shipped = self._order(user=me, status=Order.Status.SHIPPED)
        for o in (paid, shipped):
            self.client.post(reverse("order_cancel", args=[o.pk]))
            o.refresh_from_db()
            self.assertNotEqual(o.status, Order.Status.CANCELED)

    def test_get_not_allowed(self):
        order = self._place_guest_order()
        self.assertEqual(self.client.get(reverse("order_cancel", args=[order.pk])).status_code, 405)

    def test_cancel_button_visibility(self):
        order = self._place_guest_order()
        url = reverse("order_success", args=[order.pk])
        self.assertContains(self.client.get(url), "Скасувати замовлення")
        self.client.post(reverse("order_cancel", args=[order.pk]))
        page = self.client.get(url)
        self.assertContains(page, "скасовано")
        self.assertNotContains(page, 'class="order-cancel"')


TG = dict(TELEGRAM_BOT_TOKEN="123:secret-token", TELEGRAM_CHAT_IDS=["111", "222"], TELEGRAM_ASYNC=False,
          SITE_URL="https://shop.example")


class TelegramNotificationTests(TestCase):
    def setUp(self):
        from unittest import mock
        call_command("seed_shop", verbosity=0)
        self.product = Product.objects.filter(variants__isnull=True).first()
        self.sent = []
        patcher = mock.patch("internet_store.notifications._api_call",
                             side_effect=lambda method, payload, token=None: self.sent.append((method, payload)))
        self.api = patcher.start()
        self.addCleanup(patcher.stop)

    def texts(self):
        return [p["text"] for m, p in self.sent if m == "sendMessage"]

    def _checkout(self, name="Іван", method=None):
        self.client.post(reverse("cart_add", args=[self.product.pk]), {"quantity": 2})
        data = {"name": name, "phone": "+380501112233", "city": "Київ", "address": "НП №1", "comment": "Подзвоніть"}
        if method:
            data["payment_method"] = method
        return self.client.post(reverse("checkout"), data)

    def test_nothing_sent_when_not_configured(self):
        with self.captureOnCommitCallbacks(execute=True):
            self._checkout()
        self.assertEqual(self.sent, [])

    @override_settings(**TG)
    def test_new_order_goes_to_every_chat_with_details(self):
        with self.captureOnCommitCallbacks(execute=True):
            self._checkout()
        order = Order.objects.get()
        self.assertEqual([p["chat_id"] for m, p in self.sent], ["111", "222"])
        text = self.texts()[0]
        for part in (f"Нове замовлення №{order.pk}", "Іван", "+380501112233", "Київ", "× 2", "Разом", "Подзвоніть",
                     f"https://shop.example/admin/internet_store/order/{order.pk}/change/"):
            self.assertIn(part, text)
        self.assertEqual(self.sent[0][1]["parse_mode"], "HTML")

    @override_settings(**TG)
    def test_user_input_is_html_escaped(self):
        with self.captureOnCommitCallbacks(execute=True):
            self._checkout(name="<b>Хакер</b> & <script>")
        text = self.texts()[0]
        self.assertNotIn("<script>", text)
        self.assertIn("&lt;b&gt;Хакер&lt;/b&gt; &amp; &lt;script&gt;", text)

    @override_settings(**TG)
    def test_telegram_failure_does_not_break_checkout(self):
        from internet_store import notifications
        self.api.side_effect = notifications.TelegramError("HTTP 401 Unauthorized")
        with self.captureOnCommitCallbacks(execute=True):
            r = self._checkout()
        self.assertEqual(r.status_code, 302)
        self.assertEqual(Order.objects.count(), 1)

    @override_settings(**TG)
    def test_unexpected_error_in_sender_does_not_break_checkout_and_hides_token(self):
        self.api.side_effect = RuntimeError("boom https://api.telegram.org/bot123:secret-token/sendMessage")
        with self.assertLogs("internet_store.notifications", level="WARNING") as logs:
            with self.captureOnCommitCallbacks(execute=True):
                r = self._checkout()
        self.assertEqual(r.status_code, 302)
        self.assertNotIn("secret-token", "\n".join(logs.output))

    @override_settings(**TG, **LQ)
    def test_payment_notified_once_even_if_callback_repeats(self):
        from . import payments
        order = Order.objects.create(name="П", phone="1", city="К", address="А", total=100, payment_method="online")
        data = payments.encode({"order_id": f"{order.pk}-1", "status": "success", "currency": "UAH", "amount": 100.0})
        for _ in range(2):
            with self.captureOnCommitCallbacks(execute=True):
                self.client.post(reverse("liqpay_callback"), {"data": data, "signature": payments.sign(data)})
        paid = [t for t in self.texts() if "оплачено" in t]
        self.assertEqual(len(paid), 2)  # 2 чати × 1 подія: повторний callback нового сповіщення не дає
        self.assertIn(f"№{order.pk}", paid[0])

    @override_settings(**TG)
    def test_customer_cancel_is_notified(self):
        with self.captureOnCommitCallbacks(execute=True):
            self._checkout()
        order = Order.objects.get()
        self.sent.clear()
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("order_cancel", args=[order.pk]))
        self.assertIn("скасував замовлення", self.texts()[0])

    @override_settings(**TG)
    def test_review_is_notified(self):
        with self.captureOnCommitCallbacks(execute=True):
            Review.objects.create(product=self.product, name="Олена", rating=4, text="Гарні <кросівки>")
        text = self.texts()[0]
        self.assertIn("4/5", text)
        self.assertIn(self.product.name, text)
        self.assertIn("Олена", text)
        self.assertIn("Гарні &lt;кросівки&gt;", text)

    @override_settings(**TG)
    def test_chat_notifies_only_first_unread_customer_message(self):
        from .models import ChatMessage, ChatThread
        thread = ChatThread.objects.create()
        with self.captureOnCommitCallbacks(execute=True):
            ChatMessage.objects.create(thread=thread, text="Є розмір 41?", product=self.product)
        self.assertEqual(len(self.texts()), 2)  # 2 чати
        self.assertIn("Є розмір 41?", self.texts()[0])
        self.sent.clear()
        with self.captureOnCommitCallbacks(execute=True):
            ChatMessage.objects.create(thread=thread, text="Ало?")  # ще непрочитане попереднє
            ChatMessage.objects.create(thread=thread, seller=True, text="Так, є")  # відповідь продавця
        self.assertEqual(self.sent, [])

    @override_settings(**TG)
    def test_long_content_is_sent_within_limit(self):
        from . import notifications
        notifications.send("x" * 5000)
        self.assertLessEqual(len(self.texts()[0]), notifications.MAX_LEN)

    @override_settings(**TG)
    def test_management_commands(self):
        from io import StringIO
        self.api.side_effect = None
        with mock_api_result([{"message": {"chat": {"id": 555, "type": "private", "first_name": "Продавець"}}}]) as m:
            out = StringIO()
            call_command("telegram_chat_id", stdout=out)
        self.assertIn("555", out.getvalue())
        self.assertIn("Продавець", out.getvalue())
        out = StringIO()
        call_command("telegram_test", stdout=out)
        self.assertEqual(out.getvalue().count("OK"), 2)


def mock_api_result(result):
    from unittest import mock
    return mock.patch("internet_store.notifications._api_call", return_value=result)


class TelegramReplyTests(TestCase):
    """Відповідь продавця з Telegram (Reply на «Чат №N») потрапляє покупцеві в чат."""

    def setUp(self):
        from unittest import mock
        from .models import ChatMessage, ChatThread
        self.thread = ChatThread.objects.create()
        self.question = ChatMessage.objects.create(thread=self.thread, seller=False, text="Є розмір M?")
        self.sent = []
        patcher = mock.patch("internet_store.notifications._api_call",
                             side_effect=lambda method, payload, token=None, timeout=5: self.sent.append((method, payload)))
        patcher.start()
        self.addCleanup(patcher.stop)

    def update(self, text="Так, є", chat="111", reply_text=None):
        reply_text = f"💬 Чат №{self.thread.pk} · Гість\nЄ розмір M?" if reply_text is None else reply_text
        msg = {"message_id": 7, "chat": {"id": int(chat)}, "text": text}
        if reply_text:
            msg["reply_to_message"] = {"text": reply_text}
        return {"update_id": 1, "message": msg}

    @override_settings(**TG)
    def test_reply_creates_seller_message_and_marks_read(self):
        from . import telegram_bot
        from .models import ChatMessage
        reply = telegram_bot.handle_update(self.update())
        self.assertTrue(reply.seller)
        self.assertEqual(reply.text, "Так, є")
        self.assertEqual(reply.thread_id, self.thread.pk)
        self.question.refresh_from_db()
        self.assertTrue(self.question.read)
        self.assertIn("Надіслано", self.sent[-1][1]["text"])
        self.assertEqual(ChatMessage.objects.filter(seller=True).count(), 1)

    @override_settings(**TG)
    def test_stranger_is_ignored(self):
        from . import telegram_bot
        from .models import ChatMessage
        self.assertIsNone(telegram_bot.handle_update(self.update(chat="999")))
        self.assertEqual(ChatMessage.objects.filter(seller=True).count(), 0)
        self.assertEqual(self.sent, [])

    @override_settings(**TG)
    def test_plain_message_and_foreign_reply_get_hint(self):
        from . import telegram_bot
        self.assertIsNone(telegram_bot.handle_update(self.update(reply_text="")))
        self.assertIn("Reply", self.sent[-1][1]["text"])
        self.assertIsNone(telegram_bot.handle_update(self.update(reply_text="Привіт")))
        self.assertIn("не сповіщення", self.sent[-1][1]["text"])

    @override_settings(**TG)
    def test_too_long_and_missing_thread(self):
        from . import telegram_bot
        from .models import ChatMessage
        self.assertIsNone(telegram_bot.handle_update(self.update(text="а" * 1001)))
        self.assertIsNone(telegram_bot.handle_update(self.update(reply_text="Чат №99999")))
        self.assertEqual(ChatMessage.objects.filter(seller=True).count(), 0)

    @override_settings(**TG)
    def test_notification_contains_thread_marker(self):
        from . import notifications
        with self.captureOnCommitCallbacks(execute=True):
            notifications.chat_message(self.question.pk)
        text = [p["text"] for m, p in self.sent if m == "sendMessage"][0]
        self.assertIn(f"Чат №{self.thread.pk}", text)
        self.assertIn("Reply", text)

    @override_settings(**TG)
    def test_poll_once_advances_offset(self):
        from unittest import mock
        from . import telegram_bot
        with mock.patch("internet_store.notifications._api_call",
                        side_effect=lambda m, p, token=None, timeout=5: [self.update()] if m == "getUpdates" else None):
            self.assertEqual(telegram_bot.poll_once(), 2)


class SecuritySettingsTests(TestCase):
    """Налаштування безпеки перевіряємо в окремому процесі: вони читаються під час імпорту."""

    def run_settings(self, **env):
        import os
        import subprocess
        import sys
        from pathlib import Path
        base = {k: v for k, v in os.environ.items() if not k.startswith(("DJANGO_", "DB_"))}
        base.update({"DB_ENGINE": "sqlite", **env})
        code = ("import django,os;os.environ['DJANGO_SETTINGS_MODULE']='store.settings';"
                "from django.conf import settings as s;"
                "print(s.DEBUG,s.SESSION_COOKIE_SECURE,s.SECURE_SSL_REDIRECT,s.SECURE_HSTS_SECONDS)")
        return subprocess.run([sys.executable, "-c", code], env=base, capture_output=True, text=True,
                              cwd=Path(__file__).resolve().parent.parent)

    def test_production_requires_secret_key(self):
        r = self.run_settings()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("DJANGO_SECRET_KEY", r.stderr)

    def test_production_defaults_are_secure(self):
        r = self.run_settings(DJANGO_SECRET_KEY="x" * 60)
        self.assertEqual(r.stdout.split(), ["False", "True", "True", "3600"])

    def test_debug_mode_works_without_secrets(self):
        r = self.run_settings(DJANGO_DEBUG="1")
        self.assertEqual(r.stdout.split(), ["True", "False", "False", "0"])

    def test_postgres_requires_password_in_production(self):
        r = self.run_settings(DJANGO_SECRET_KEY="x" * 60, DB_ENGINE="postgres")
        self.assertIn("DB_PASSWORD", r.stderr)


FORUM = dict(TELEGRAM_BOT_TOKEN="123:secret-token", TELEGRAM_CHAT_IDS=[], TELEGRAM_FORUM_CHAT_ID="-100500",
             TELEGRAM_ASYNC=False, SITE_URL="https://shop.example")


class TelegramForumTests(TestCase):
    """Група з темами: кожен чат покупця — окрема тема, відповідь пишуть прямо в ній."""

    def setUp(self):
        from unittest import mock
        from .models import ChatMessage, ChatThread
        self.thread = ChatThread.objects.create()
        self.msg = ChatMessage.objects.create(thread=self.thread, seller=False, text="Є розмір M?")
        self.sent, self.fail_once = [], []

        def fake(method, payload, token=None, timeout=5):
            self.sent.append((method, payload))
            if method == "createForumTopic":
                return {"message_thread_id": 40 + sum(1 for m, _ in self.sent if m == "createForumTopic")}
            if method == "sendMessage" and self.fail_once:
                from internet_store.notifications import TelegramError
                raise TelegramError(self.fail_once.pop())
        patcher = mock.patch("internet_store.notifications._api_call", side_effect=fake)
        patcher.start()
        self.addCleanup(patcher.stop)

    def methods(self):
        return [m for m, _ in self.sent]

    @override_settings(**FORUM)
    def test_first_message_creates_topic_next_reuses_it(self):
        from . import notifications
        from .models import ChatMessage
        notifications.chat_message(self.msg.pk)
        self.assertEqual(self.methods(), ["createForumTopic", "sendMessage"])
        self.assertIn(f"Чат №{self.thread.pk}", self.sent[0][1]["name"])
        self.assertEqual(self.sent[1][1]["chat_id"], "-100500")
        self.assertEqual(self.sent[1][1]["message_thread_id"], 41)
        self.thread.refresh_from_db()
        self.assertEqual(self.thread.telegram_topic_id, 41)
        second = ChatMessage.objects.create(thread=self.thread, seller=False, text="Ще питання")
        notifications.chat_message(second.pk)
        self.assertEqual(self.methods(), ["createForumTopic", "sendMessage", "sendMessage"])

    @override_settings(**FORUM)
    def test_every_customer_message_is_sent_in_forum_mode(self):
        from .models import ChatMessage
        with self.captureOnCommitCallbacks(execute=True):
            ChatMessage.objects.create(thread=self.thread, seller=False, text="Перше")
            ChatMessage.objects.create(thread=self.thread, seller=False, text="Друге")
        self.assertEqual(self.methods().count("sendMessage"), 2)

    @override_settings(**FORUM)
    def test_deleted_topic_is_recreated(self):
        from . import notifications
        self.thread.telegram_topic_id = 7
        self.thread.save()
        self.fail_once.append("Bad Request: message thread not found")
        notifications.chat_message(self.msg.pk)
        self.assertEqual(self.methods(), ["sendMessage", "createForumTopic", "sendMessage"])
        self.thread.refresh_from_db()
        self.assertEqual(self.thread.telegram_topic_id, 41)

    @override_settings(**FORUM)
    def test_message_in_topic_becomes_seller_reply(self):
        from . import telegram_bot
        self.thread.telegram_topic_id = 41
        self.thread.save()
        upd = {"update_id": 1, "message": {"message_id": 9, "message_thread_id": 41, "chat": {"id": -100500},
                                           "text": "Так, є", "reply_to_message": {"message_id": 41}}}
        reply = telegram_bot.handle_update(upd)
        self.assertTrue(reply.seller)
        self.assertEqual(reply.thread_id, self.thread.pk)
        self.msg.refresh_from_db()
        self.assertTrue(self.msg.read)
        self.assertEqual(self.methods(), ["setMessageReaction"])

    @override_settings(**FORUM)
    def test_unknown_topic_and_other_groups_ignored(self):
        from . import telegram_bot
        from .models import ChatMessage
        base = {"message_id": 9, "message_thread_id": 99, "chat": {"id": -100500}, "text": "привіт"}
        self.assertIsNone(telegram_bot.handle_update({"update_id": 1, "message": base}))
        self.assertIsNone(telegram_bot.handle_update({"update_id": 2, "message": {**base, "chat": {"id": -1}}}))
        self.assertEqual(ChatMessage.objects.filter(seller=True).count(), 0)
        self.assertEqual(self.sent, [])

    @override_settings(**FORUM)
    def test_orders_go_to_forum_general(self):
        from . import notifications
        notifications.send("тест")
        self.assertEqual(self.sent[0][1]["chat_id"], "-100500")
        self.assertNotIn("message_thread_id", self.sent[0][1])


class EmailVerificationTests(TestCase):
    DATA = {"last_name": "Коваль", "first_name": "Анна", "patronymic": "Іванівна", "email": "Anna@Example.com", "phone": "+380501112233",
            "password1": "Str0ng-pass-91", "password2": "Str0ng-pass-91"}

    def setUp(self):
        from django.core import mail
        self.mail = mail

    def start(self, **extra):
        return self.client.post(reverse("register"), {**self.DATA, **extra})

    def code(self):
        return re.search(r"\b(\d{6})\b", self.mail.outbox[-1].body).group(1)

    def users(self):
        from django.contrib.auth import get_user_model
        return get_user_model().objects.filter(email="anna@example.com")

    def test_register_sends_six_digit_code_and_creates_no_account_yet(self):
        r = self.start()
        self.assertRedirects(r, reverse("register_verify"))
        self.assertEqual(len(self.mail.outbox), 1)
        self.assertEqual(self.mail.outbox[0].to, ["anna@example.com"])
        self.assertRegex(self.mail.outbox[0].subject, r"\d{6}")
        self.assertFalse(self.users().exists())
        self.assertNotIn("_auth_user_id", self.client.session)
        from .models import PendingRegistration
        pending = PendingRegistration.objects.get()
        self.assertNotIn("Str0ng", pending.password_hash.split("$")[0])  # пароль не у відкритому вигляді
        self.assertNotIn(self.code(), pending.code_hash)

    def test_correct_code_creates_account_and_logs_in(self):
        self.start()
        r = self.client.post(reverse("register_verify"), {"code": self.code()})
        self.assertRedirects(r, reverse("account"))
        user = self.users().get()
        self.assertEqual(user.profile.phone, "+380501112233")
        self.assertTrue(user.check_password("Str0ng-pass-91"))
        self.assertEqual(int(self.client.session["_auth_user_id"]), user.pk)
        from .models import PendingRegistration
        self.assertFalse(PendingRegistration.objects.exists())

    def test_wrong_code_rejected_and_locked_after_five_attempts(self):
        self.start()
        good = self.code()
        bad = "000000" if good != "000000" else "111111"
        for _ in range(4):
            self.assertContains(self.client.post(reverse("register_verify"), {"code": bad}), "Невірний код")
        self.assertContains(self.client.post(reverse("register_verify"), {"code": bad}), "Надішліть новий код")
        r = self.client.post(reverse("register_verify"), {"code": good})  # навіть правильний код уже не діє
        self.assertContains(r, "Забагато невдалих спроб")
        self.assertFalse(self.users().exists())

    def test_code_expires(self):
        from datetime import timedelta

        from django.utils import timezone

        from .models import PendingRegistration
        self.start()
        PendingRegistration.objects.update(sent_at=timezone.now() - timedelta(minutes=16))
        r = self.client.post(reverse("register_verify"), {"code": self.code()})
        self.assertContains(r, "Термін дії коду минув")
        self.assertFalse(self.users().exists())

    def test_resend_has_cooldown_and_replaces_code(self):
        from datetime import timedelta

        from django.utils import timezone

        from .models import PendingRegistration
        self.start()
        first = self.code()
        self.client.post(reverse("register_verify"), {"action": "resend"})
        self.assertEqual(len(self.mail.outbox), 1)  # занадто рано
        PendingRegistration.objects.update(sent_at=timezone.now() - timedelta(seconds=61))
        self.client.post(reverse("register_verify"), {"action": "resend"})
        self.assertEqual(len(self.mail.outbox), 2)
        second = self.code()
        if second != first:
            self.client.post(reverse("register_verify"), {"code": first})
            self.assertFalse(self.users().exists())  # старий код анульовано
        self.client.post(reverse("register_verify"), {"code": second})
        self.assertTrue(self.users().exists())

    def test_verify_page_needs_started_registration(self):
        self.assertRedirects(self.client.get(reverse("register_verify")), reverse("register"))

    def test_change_email_cancels_pending(self):
        from .models import PendingRegistration
        self.start()
        self.assertRedirects(self.client.post(reverse("register_cancel")), reverse("register"))
        # запис лишається (щоб не обнулявся ліміт листів), але сесія про нього забуває
        self.assertRedirects(self.client.get(reverse("register_verify")), reverse("register"))

    def test_existing_email_rejected_before_sending(self):
        from django.contrib.auth import get_user_model
        get_user_model().objects.create_user("anna@example.com", "anna@example.com", "Some-pass-12345")
        r = self.start()
        self.assertContains(r, "уже існує")
        self.assertEqual(self.mail.outbox, [])

    def test_resubmitting_same_email_does_not_spam(self):
        self.start()
        self.start()
        self.assertEqual(len(self.mail.outbox), 1)  # кулдаун: другий лист не надсилається
        self.client.post(reverse("register_verify"), {"code": self.code()})
        self.assertTrue(self.users().exists())

    def test_mail_failure_shows_error_and_keeps_nothing(self):
        from unittest import mock

        from .models import PendingRegistration
        with mock.patch("internet_store.email_verification.send_mail", side_effect=OSError("smtp down")):
            r = self.start()
        self.assertContains(r, "Не вдалося надіслати лист")
        self.assertFalse(PendingRegistration.objects.exists())

    def test_next_url_is_kept_through_verification(self):
        self.client.post(reverse("register"), {**self.DATA, "next": "/cart/"})
        r = self.client.post(reverse("register_verify"), {"code": self.code()})
        self.assertRedirects(r, "/cart/", fetch_redirect_response=False)


class PromoCodeTests(TestCase):
    def setUp(self):
        call_command("seed_shop", verbosity=0)
        from .models import PromoCode
        self.PromoCode = PromoCode
        self.product = Product.objects.filter(variants__isnull=True).first()
        self.product.price, self.product.old_price = Decimal("500"), None
        self.product.save()
        self.client.post(reverse("cart_add", args=[self.product.pk]), {"quantity": 2})  # 1000 ₴

    def promo(self, code="WELCOME10", **kw):
        kw.setdefault("kind", "percent")
        kw.setdefault("value", Decimal("10"))
        return self.PromoCode.objects.create(code=code, **kw)

    def apply(self, code):
        return self.client.post(reverse("promo_apply"), {"code": code, "next": reverse("cart")}, follow=True)

    def order_data(self, **extra):
        return {"name": "Іван", "phone": "+380501112233", "email": "i@example.com", "city": "Київ", "address": "НП 1", **extra}

    def test_percent_discount_in_cart_and_order(self):
        self.promo()
        r = self.apply(" welcome10 ")  # регістр і пробіли не важливі
        self.assertContains(r, "WELCOME10")
        self.assertEqual(r.context["discount"], Decimal("100.00"))
        self.assertEqual(r.context["total"], Decimal("900.00"))
        self.client.post(reverse("checkout"), self.order_data())
        order = Order.objects.get()
        self.assertEqual((order.discount, order.total, order.promo_code), (Decimal("100.00"), Decimal("900.00"), "WELCOME10"))
        self.assertEqual(order.promo.used_count, 1)

    def test_fixed_discount_capped_by_cart_total(self):
        self.promo(kind="fixed", value=Decimal("5000"))
        r = self.apply("WELCOME10")
        self.assertEqual(r.context["total"], Decimal("0.00"))

    def test_unknown_expired_inactive_and_minimum(self):
        from datetime import timedelta

        from django.utils import timezone
        self.assertContains(self.apply("NOPE"), "не існує")
        self.promo("OLD", ends_at=timezone.now() - timedelta(days=1))
        self.assertContains(self.apply("OLD"), "недійсний")
        self.promo("OFF", is_active=False)
        self.assertContains(self.apply("OFF"), "недійсний")
        self.promo("BIG", min_order=Decimal("5000"))
        self.assertContains(self.apply("BIG"), "діє від 5000")
        self.assertNotIn("promo", self.client.session)

    def test_usage_limit_counts_only_non_canceled_orders(self):
        promo = self.promo(max_uses=1)
        self.apply("WELCOME10")
        self.client.post(reverse("checkout"), self.order_data())
        order = Order.objects.get()
        self.client.post(reverse("cart_add", args=[self.product.pk]), {"quantity": 1})
        self.assertContains(self.apply("WELCOME10"), "максимальну кількість")
        order.status = Order.Status.CANCELED
        order.save()
        self.assertEqual(promo.used_count, 0)
        self.assertContains(self.apply("WELCOME10"), "застосовано")

    def test_limit_is_rechecked_at_order_time(self):
        promo = self.promo(max_uses=1)
        self.apply("WELCOME10")
        Order.objects.create(name="X", phone="1", city="c", address="a", promo=promo, promo_code="WELCOME10")
        r = self.client.post(reverse("checkout"), self.order_data(), follow=True)
        self.assertContains(r, "максимальну кількість")
        self.assertEqual(Order.objects.count(), 1)  # нове замовлення не створено

    def test_once_per_customer_by_email_and_phone(self):
        self.promo(once_per_customer=True)
        self.apply("WELCOME10")
        self.client.post(reverse("checkout"), self.order_data())
        self.assertEqual(Order.objects.count(), 1)
        self.client.post(reverse("cart_add", args=[self.product.pk]), {"quantity": 1})
        self.apply("WELCOME10")  # гість: перевірка за email/телефоном відбудеться при оформленні
        r = self.client.post(reverse("checkout"), self.order_data(email="other@example.com", phone="050 111 22 33"), follow=True)
        self.assertContains(r, "вже використовували")
        self.assertEqual(Order.objects.count(), 1)

    def test_exclude_sale_items(self):
        self.promo(exclude_sale=True)
        self.product.old_price = Decimal("700")
        self.product.save()
        self.assertContains(self.apply("WELCOME10"), "не поширюється на SALE")

    def test_remove_code(self):
        self.promo()
        self.apply("WELCOME10")
        self.client.post(reverse("promo_remove"), {"next": reverse("cart")})
        r = self.client.get(reverse("cart"))
        self.assertIsNone(r.context["promo"])
        self.assertEqual(r.context["total"], Decimal("1000"))

    def test_code_invalidated_when_cart_changes(self):
        self.promo(min_order=Decimal("900"))
        self.apply("WELCOME10")
        key = list(self.client.session["cart"])[0]
        self.client.post(reverse("cart_update", args=[key]), {"quantity": 1})  # 500 < 900
        r = self.client.get(reverse("cart"))
        self.assertIsNone(r.context["promo"])
        self.assertContains(r, "діє від 900")

    @override_settings(**TG)
    def test_discounted_total_is_what_gets_paid_and_notified(self):
        from unittest import mock
        self.promo()
        self.apply("WELCOME10")
        sent = []
        with mock.patch("internet_store.notifications._api_call", side_effect=lambda m, p, token=None, timeout=5: sent.append(p)):
            with self.captureOnCommitCallbacks(execute=True):
                self.client.post(reverse("checkout"), self.order_data())
        self.assertIn("WELCOME10", sent[0]["text"])
        self.assertIn("900", sent[0]["text"])

    def test_admin_lists_promocodes(self):
        from django.contrib.auth import get_user_model
        self.promo()
        self.client.force_login(get_user_model().objects.create_superuser("root", "r@example.com", "Root-pass-12345"))
        self.assertContains(self.client.get("/admin/internet_store/promocode/"), "WELCOME10")


class CatalogFilterTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        from .models import Category
        cls.cat = Category.objects.create(name="Взуття", slug="shoes")
        cls.other = Category.objects.create(name="Одяг", slug="clothes")

        def make(name, price, cat=cls.cat, old=None, variants=()):
            p = Product.objects.create(category=cat, name=name, slug=f"p{Product.objects.count()}",
                                       price=Decimal(price), old_price=Decimal(old) if old else None)
            for size, color, stock in variants:
                ProductVariant.objects.create(product=p, size=size, color_name=color, stock=stock)
            return p
        cls.runner = make("Кросівки Біг", "1000", variants=[("42", "Чорний", 3), ("43", "Білий", 0)])
        cls.boot = make("Черевики Зима", "3000", old="4000", variants=[("43", "Чорний", 2), ("44", "Коричневий", 5)])
        cls.sandal = make("Сандалі Літо", "500", variants=[("42", "Білий", 0)])  # усе розпродано
        cls.cap = make("Кепка", "300", cat=cls.other)  # без варіантів

    def names(self, **params):
        r = self.client.get(reverse("catalog"), params)
        self.assertEqual(r.status_code, 200)
        return sorted(p.name for p in r.context["page"])

    def test_price_range(self):
        self.assertEqual(self.names(price_min="400", price_max="1500"), ["Кросівки Біг", "Сандалі Літо"])
        self.assertEqual(self.names(price_min="2000"), ["Черевики Зима"])
        self.assertEqual(self.names(price_min="1500", price_max="400"), ["Кросівки Біг", "Сандалі Літо"])  # поміняно місцями

    def test_bad_price_is_ignored(self):
        self.assertEqual(len(self.names(price_min="abc", price_max="-5")), 4)

    def test_size_filter_only_counts_items_in_stock(self):
        self.assertEqual(self.names(size="42"), ["Кросівки Біг"])  # сандалі 42 розпродано
        self.assertEqual(self.names(size=["42", "44"]), ["Кросівки Біг", "Черевики Зима"])

    def test_color_filter_case_insensitive(self):
        self.assertEqual(self.names(color="чорний"), ["Кросівки Біг", "Черевики Зима"])
        self.assertEqual(self.names(color="БІЛИЙ"), [])  # білі кросівки та сандалі розпродані

    def test_size_and_color_must_match_one_variant(self):
        self.assertEqual(self.names(size="43", color="Чорний"), ["Черевики Зима"])  # у кросівків 43 — білий і розпродано
        self.assertEqual(self.names(size="44", color="Чорний"), [])

    def test_in_stock_and_sale(self):
        self.assertEqual(self.names(in_stock="1"), ["Кепка", "Кросівки Біг", "Черевики Зима"])
        self.assertEqual(self.names(sale="1"), ["Черевики Зима"])
        self.assertEqual(self.names(sale="1", in_stock="1", price_max="1000"), [])

    def test_category_and_filters_combine(self):
        r = self.client.get(reverse("catalog_category", args=["shoes"]), {"price_max": "1000"})
        self.assertEqual(sorted(p.name for p in r.context["page"]), ["Кросівки Біг", "Сандалі Літо"])
        self.assertEqual(r.context["title"], "Взуття")

    def test_facets_list_only_available_options(self):
        r = self.client.get(reverse("catalog_category", args=["shoes"]))
        facets = r.context["facets"]
        self.assertEqual(facets["sizes"], ["42", "43", "44"])
        self.assertEqual([c["name"] for c in facets["colors"]], ["Коричневий", "Чорний"])  # «Білий» розпродано
        self.assertEqual((facets["price_min"], facets["price_max"]), (Decimal("500"), Decimal("3000")))
        self.assertContains(r, 'name="size" value="44"')

    def test_sorting(self):
        def order(sort):
            r = self.client.get(reverse("catalog"), {"sort": sort})
            return [p.name for p in r.context["page"]]
        self.assertEqual(order("price")[0], "Кепка")
        self.assertEqual(order("-price")[0], "Черевики Зима")
        self.assertEqual(order("name")[0], "Кепка")
        self.assertEqual(len(order("hack'; drop")), 4)  # невідоме значення → сортування за замовчуванням

    def test_selected_filters_stay_checked_and_pagination_keeps_them(self):
        r = self.client.get(reverse("catalog"), {"size": "42", "in_stock": "1"})
        self.assertContains(r, 'value="42" checked')
        self.assertContains(r, "Фільтри (2)")
        self.assertIn("size=42", r.context["querystring"])

    def test_empty_result_offers_reset(self):
        r = self.client.get(reverse("catalog"), {"price_min": "99999"})
        self.assertContains(r, "Скинути фільтри")

    def test_filters_work_with_search(self):
        self.assertEqual(self.names(q="кросівки", size="42"), ["Кросівки Біг"])
        self.assertEqual(self.names(q="кросівки", size="44"), [])

    def test_search_finds_by_color_and_word_endings(self):
        self.assertEqual(self.names(q="чорні кросівки"), ["Кросівки Біг"])  # «чорні» → основа «чорн» (колір «Чорний»)
        self.assertEqual(self.names(q="коричневі черевики"), ["Черевики Зима"])
        self.assertEqual(self.names(q="кепки"), ["Кепка"])
        self.assertEqual(self.names(q="42"), ["Кросівки Біг", "Сандалі Літо"])  # за розміром
        self.assertEqual(self.names(q="шапка"), [])


class FullNameTests(TestCase):
    DATA = {"last_name": "Коваль", "first_name": "Анна", "patronymic": "Іванівна", "email": "anna@example.com",
            "phone": "+380501112233", "password1": "Str0ng-pass-91", "password2": "Str0ng-pass-91"}

    def make_user(self, **extra):
        register_and_verify(self.client, **{**self.DATA, **extra})
        from django.contrib.auth import get_user_model
        return get_user_model().objects.get(email=extra.get("email", self.DATA["email"]))

    def test_registration_stores_last_name_and_patronymic(self):
        user = self.make_user()
        self.assertEqual((user.last_name, user.first_name, user.profile.patronymic), ("Коваль", "Анна", "Іванівна"))
        from .models import full_name
        self.assertEqual(full_name(user), "Коваль Анна Іванівна")

    def test_patronymic_is_optional_last_name_is_required(self):
        user = self.make_user(patronymic="")
        self.assertEqual(user.profile.patronymic, "")
        self.client.logout()
        data = {**self.DATA, "email": "x@example.com", "last_name": ""}
        r = self.client.post(reverse("register"), data)
        self.assertEqual(r.status_code, 200)
        self.assertIn("last_name", r.context["form"].errors)

    def test_names_reject_digits_and_markup_but_accept_apostrophe_and_hyphen(self):
        for bad in ("Ковал3ь", "<b>Коваль</b>", "Коваль!", "'"):
            r = self.client.post(reverse("register"), {**self.DATA, "last_name": bad})
            self.assertEqual(r.status_code, 200, bad)
            self.assertIn("last_name", r.context["form"].errors, bad)
        for good in ("Коваль-Петренко", "Мельник", "О'Коннор", "Гузь  Іванна"):
            self.client.logout()
            r = self.client.post(reverse("register"), {**self.DATA, "last_name": good,
                                                       "email": f"{abs(hash(good))}@example.com"})
            self.assertEqual(r.status_code, 302, good)

    def test_profile_shows_and_saves_patronymic(self):
        user = self.make_user()
        r = self.client.get(reverse("account"))
        self.assertContains(r, 'value="Іванівна"')
        r = self.client.post(reverse("account"), {
            "last_name": "Шевченко", "first_name": "Анна", "patronymic": "Петрівна", "email": "anna@example.com",
            "phone": "", "city": "", "address": ""})
        self.assertRedirects(r, reverse("account"))
        user.refresh_from_db()
        user.profile.refresh_from_db()
        self.assertEqual((user.last_name, user.profile.patronymic), ("Шевченко", "Петрівна"))

    def test_checkout_prefills_full_name(self):
        call_command("seed_shop", verbosity=0)
        self.make_user()
        product = Product.objects.filter(variants__isnull=True).first()
        self.client.post(reverse("cart_add", args=[product.pk]), {"quantity": 1})
        r = self.client.get(reverse("checkout"))
        self.assertEqual(r.context["form"].initial["name"], "Коваль Анна Іванівна")
        self.assertContains(r, "Прізвище Ім&#x27;я По батькові")

    def test_admin_profile_inline_has_patronymic(self):
        from django.contrib.auth import get_user_model
        user = self.make_user()
        self.client.force_login(get_user_model().objects.create_superuser("root", "r@example.com", "Root-pass-12345"))
        self.assertContains(self.client.get(f"/admin/auth/user/{user.pk}/change/"), "По батькові")


NP = dict(NOVA_POSHTA_API_KEY="test-key")


class TrackingTests(TestCase):
    TTN = "20450123456789"

    def setUp(self):
        from django.contrib.auth import get_user_model
        from django.core.cache import cache
        cache.clear()
        self.user = get_user_model().objects.create_user("t@example.com", "t@example.com", "Track-pass-12345")
        self.order = Order.objects.create(user=self.user, name="Коваль Анна", phone="+380501112233", email="t@example.com",
                                          city="Київ", address="НП 1", ttn=self.TTN, status=Order.Status.SHIPPED)
        self.client.force_login(self.user)

    def np_response(self, status="Прямує до міста Київ", code="5", **extra):
        return [{"Number": self.TTN, "Status": status, "StatusCode": code, **extra}]

    def page(self):
        return self.client.get(reverse("account_order", args=[self.order.pk]))

    @override_settings(**NP)
    def test_status_shown_on_order_page(self):
        from unittest import mock
        with mock.patch("internet_store.novaposhta._call", return_value=self.np_response(WarehouseRecipient="Відділення №5")) as m:
            r = self.page()
        self.assertContains(r, self.TTN)
        self.assertContains(r, "Прямує до міста Київ")
        self.assertContains(r, "Відділення №5")
        self.assertContains(r, f"cargo_number={self.TTN}")
        self.assertEqual(m.call_args.args[:2], ("TrackingDocument", "getStatusDocuments"))
        self.assertEqual(m.call_args.args[2], {"Documents": [{"DocumentNumber": self.TTN}]})

    @override_settings(**NP)
    def test_status_is_cached(self):
        from unittest import mock
        with mock.patch("internet_store.novaposhta._call", return_value=self.np_response()) as m:
            self.page()
            self.page()
        self.assertEqual(m.call_count, 1)

    @override_settings(**NP)
    def test_delivered_state_class(self):
        from unittest import mock
        with mock.patch("internet_store.novaposhta._call", return_value=self.np_response("Відправлення отримано", "9")):
            self.assertContains(self.page(), "trk-delivered")

    @override_settings(**NP)
    def test_api_failure_still_shows_ttn_and_link(self):
        from unittest import mock

        from .novaposhta import NovaPoshtaError
        with mock.patch("internet_store.novaposhta._call", side_effect=NovaPoshtaError("down")):
            r = self.page()
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, self.TTN)
        self.assertNotContains(r, "badge-st trk-")

    def test_without_api_key_no_request_is_made(self):
        from unittest import mock
        with mock.patch("internet_store.novaposhta._call") as m:
            r = self.page()
        self.assertFalse(m.called)
        self.assertContains(r, self.TTN)  # номер і посилання на сайт Нової пошти є завжди

    @override_settings(**NP)
    def test_no_ttn_no_block_and_no_request(self):
        from unittest import mock
        self.order.ttn = ""
        self.order.save()
        with mock.patch("internet_store.novaposhta._call") as m:
            self.assertNotContains(self.page(), "Відстеження посилки")
        self.assertFalse(m.called)

    def test_orders_list_shows_ttn(self):
        self.assertContains(self.client.get(reverse("account_orders")), f"ТТН {self.TTN}")

    def test_ttn_validation(self):
        from django.core.exceptions import ValidationError
        for bad in ("123", "2045012345678a", "20450123456789 "):
            self.order.ttn = bad
            with self.assertRaises(ValidationError, msg=bad):
                self.order.full_clean()
        self.order.ttn = self.TTN
        self.order.full_clean()

    def test_admin_email_when_ttn_is_set_not_when_unchanged(self):
        from django.contrib.auth import get_user_model
        from django.core import mail
        admin_user = get_user_model().objects.create_superuser("root", "r@example.com", "Root-pass-12345")
        self.client.force_login(admin_user)
        self.order.ttn = ""
        self.order.save()
        url = f"/admin/internet_store/order/{self.order.pk}/change/"
        data = {"name": self.order.name, "phone": self.order.phone, "email": self.order.email, "city": "Київ",
                "address": "НП 1", "comment": "", "ttn": self.TTN, "status": "shipped", "payment_method": "cod",
                "payment_status": "unpaid", "total": "0", "user": self.user.pk,
                "items-TOTAL_FORMS": "0", "items-INITIAL_FORMS": "0", "payments-TOTAL_FORMS": "0",
                "payments-INITIAL_FORMS": "0"}
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            r = self.client.post(url, data)
        self.assertEqual(r.status_code, 302, getattr(r, "context", None) and r.context["adminform"].form.errors)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn(self.TTN, mail.outbox[0].body)
        self.assertEqual(mail.outbox[0].to, ["t@example.com"])
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(url, data)
        self.assertEqual(len(mail.outbox), 1)  # ТТН не змінювали — другого листа немає


@override_settings(STOCK_NOTIFY_ASYNC=False, SITE_URL="https://shop.example")
class StockAlertTests(TestCase):
    def setUp(self):
        from django.core import mail

        from .models import Category, OrderItem
        self.OrderItem = OrderItem
        self.mail = mail
        cat = Category.objects.create(name="Взуття", slug="shoes")
        self.p = Product.objects.create(category=cat, name="Кросівки Біг", slug="run", price=Decimal("1000"))
        self.v42 = ProductVariant.objects.create(product=self.p, size="42", color_name="Чорний", stock=0)
        self.v43 = ProductVariant.objects.create(product=self.p, size="43", color_name="Чорний", stock=0)
        self.in_stock = ProductVariant.objects.create(product=self.p, size="44", color_name="Чорний", stock=5)

    def subscribe(self, email="buyer@example.com", variant="", **extra):
        return self.client.post(reverse("stock_subscribe"), {
            "product": self.p.pk, "variant": variant, "email": email, "next": self.p.get_absolute_url(), **extra},
            follow=True)

    def restock(self, variant, stock=3):
        variant.stock = stock
        with self.captureOnCommitCallbacks(execute=True):
            variant.save()

    def test_product_page_offers_subscription_for_sold_out_variants(self):
        r = self.client.get(self.p.get_absolute_url())
        self.assertContains(r, "Повідомити, коли з'явиться")
        self.assertContains(r, f'<option value="{self.v42.pk}">42 / Чорний</option>')
        block = r.content.decode().split('<details class="notify"')[1].split("</details>")[0]
        self.assertNotIn(f'value="{self.in_stock.pk}"', block)  # у списку лише розпродані варіанти

    def test_no_form_when_everything_in_stock(self):
        ProductVariant.objects.filter(stock=0).update(stock=1)
        self.assertNotContains(self.client.get(self.p.get_absolute_url()), "Повідомити, коли")

    def test_specific_variant_gets_email_on_restock_only_once(self):
        r = self.subscribe(variant=self.v42.pk)
        self.assertContains(r, "Напишемо на buyer@example.com")
        self.restock(self.v43)  # інший варіант — листа немає
        self.assertEqual(self.mail.outbox, [])
        self.restock(self.v42)
        self.assertEqual(len(self.mail.outbox), 1)
        msg = self.mail.outbox[0]
        self.assertEqual(msg.to, ["buyer@example.com"])
        self.assertIn("Кросівки Біг (42 / Чорний)", msg.subject)
        self.assertIn("https://shop.example/product/run/", msg.body)
        self.assertIn("/stock/unsubscribe/", msg.body)
        self.v42.stock = 0
        self.v42.save()
        self.restock(self.v42)  # зник і з'явився знову: другого листа немає, підписка одноразова
        self.assertEqual(len(self.mail.outbox), 1)

    def test_any_variant_subscription(self):
        self.subscribe()
        self.restock(self.v43)
        self.assertEqual(len(self.mail.outbox), 1)
        self.assertIn("43", self.mail.outbox[0].subject)

    def test_no_duplicate_subscription_and_same_message(self):
        self.subscribe(variant=self.v42.pk)
        r = self.subscribe(variant=self.v42.pk)
        self.assertContains(r, "Напишемо на")  # відповідь однакова: не видаємо, чи email уже був
        self.restock(self.v42)
        self.assertEqual(len(self.mail.outbox), 1)

    def test_in_stock_variant_is_rejected(self):
        r = self.subscribe(variant=self.in_stock.pk)
        self.assertContains(r, "уже є в наявності")
        from .models import StockSubscription
        self.assertFalse(StockSubscription.objects.exists())

    def test_bad_input_creates_nothing(self):
        from .models import StockSubscription
        self.assertContains(self.subscribe(email="not-an-email"), "коректний email")
        self.subscribe(variant="999999")
        self.subscribe(website="spam")
        self.client.post(reverse("stock_subscribe"), {"product": "abc", "email": "a@example.com"})
        self.assertFalse(StockSubscription.objects.exists())

    def test_rate_limit_per_session_and_cap_per_email(self):
        from .models import StockSubscription
        for n in range(12):
            self.subscribe(email=f"u{n}@example.com", variant=self.v42.pk)
        self.assertEqual(StockSubscription.objects.count(), 10)

    def test_unsubscribe_link_requires_confirmation_and_valid_token(self):
        from . import stock_alerts
        from .models import StockSubscription
        self.subscribe(variant=self.v42.pk)
        sub = StockSubscription.objects.get()
        url = reverse("stock_unsubscribe", args=[stock_alerts.token(sub)])
        self.assertContains(self.client.get(url), "Відписатися")
        self.assertTrue(StockSubscription.objects.exists())  # GET нічого не видаляє
        self.assertContains(self.client.post(url), "більше не надсилатимемо")
        self.assertFalse(StockSubscription.objects.exists())
        self.assertContains(self.client.get(reverse("stock_unsubscribe", args=["bad-token"])), "не знайдено")
        self.restock(self.v42)
        self.assertEqual(self.mail.outbox, [])

    def test_cancelled_order_restock_triggers_email(self):
        self.subscribe(variant=self.v42.pk)
        order = Order.objects.create(name="X", phone="1", city="c", address="a")
        self.OrderItem.objects.create(order=order, product=self.p, variant=self.v42, product_name="Кросівки", price=1, quantity=1)
        with self.captureOnCommitCallbacks(execute=True):
            order.status = Order.Status.CANCELED
            order.save()
        self.assertEqual(len(self.mail.outbox), 1)

    def test_mail_failure_keeps_subscription_for_next_time(self):
        from unittest import mock

        from .models import StockSubscription
        self.subscribe(variant=self.v42.pk)
        with mock.patch("internet_store.stock_alerts.send_mail", side_effect=OSError("smtp down")):
            self.restock(self.v42)
        self.assertIsNone(StockSubscription.objects.get().notified_at)

    def test_inactive_product_sends_nothing(self):
        self.subscribe(variant=self.v42.pk)
        self.p.is_active = False
        self.p.save()
        self.restock(self.v42)
        self.assertEqual(self.mail.outbox, [])

    def test_admin_lists_subscriptions(self):
        from django.contrib.auth import get_user_model
        self.subscribe(variant=self.v42.pk)
        self.client.force_login(get_user_model().objects.create_superuser("root", "r@example.com", "Root-pass-12345"))
        self.assertContains(self.client.get("/admin/internet_store/stocksubscription/"), "buyer@example.com")


class RecommendationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        from .models import Category
        cls.cat = Category.objects.create(name="Одяг", slug="clothes")
        cls.other = Category.objects.create(name="Дім", slug="home")

        def make(name, price, cat=None, **kw):
            return Product.objects.create(category=cat or cls.cat, name=name, slug=f"s{Product.objects.count()}",
                                          price=Decimal(price), **kw)
        cls.main = make("Куртка", "2000")
        cls.hat = make("Шапка", "300")
        cls.gloves = make("Рукавички", "400")
        cls.scarf = make("Шарф", "500")
        cls.cheap_t = make("Футболка", "1900")
        cls.mug = make("Кружка", "150", cat=cls.other)
        cls.hidden = make("Прихований", "350", is_active=False)

    def order(self, *products, status="new"):
        from .models import OrderItem
        o = Order.objects.create(name="X", phone="1", city="c", address="a", status=status)
        for p in products:
            OrderItem.objects.create(order=o, product=p, product_name=p.name, price=p.price, quantity=1)
        return o

    def together(self, product=None):
        from . import recommendations
        return [p.name for p in recommendations.bought_together(product or self.main)]

    def test_bought_together_ranks_by_frequency(self):
        self.order(self.main, self.hat, self.gloves)
        self.order(self.main, self.hat)
        self.order(self.main, self.hat, self.mug)
        self.order(self.gloves, self.scarf)  # без куртки: не враховується
        self.assertEqual(self.together(), ["Шапка", "Кружка", "Рукавички"])  # при рівній частоті — новіший товар

    def test_cancelled_orders_inactive_and_sold_out_are_skipped(self):
        self.order(self.main, self.hat, status="canceled")
        self.order(self.main, self.hidden)
        self.order(self.main, self.gloves)
        ProductVariant.objects.create(product=self.gloves, size="M", stock=0)  # усе розпродано
        self.assertEqual(self.together(), [])

    def test_no_orders_no_block(self):
        self.assertEqual(self.together(), [])
        r = self.client.get(self.main.get_absolute_url())
        self.assertNotContains(r, "З цим товаром купують")

    def test_similar_sorted_by_price_closeness_same_category_in_stock(self):
        from . import recommendations
        names = [p.name for p in recommendations.similar(self.main)]
        self.assertEqual(names, ["Футболка", "Шарф", "Рукавички", "Шапка"])  # без кружки (інша категорія) і прихованого
        ProductVariant.objects.create(product=self.cheap_t, size="M", stock=0)
        self.assertNotIn("Футболка", [p.name for p in recommendations.similar(self.main)])

    def test_similar_excludes_items_already_in_together_block(self):
        from . import recommendations
        names = [p.name for p in recommendations.similar(self.main, exclude_ids=[self.cheap_t.pk])]
        self.assertNotIn("Футболка", names)

    def test_similar_borrows_from_sibling_categories(self):
        from .models import Category
        parent = Category.objects.create(name="Розділ", slug="parent")
        a = Category.objects.create(name="А", slug="a", parent=parent)
        b = Category.objects.create(name="Б", slug="b", parent=parent)
        main = Product.objects.create(category=a, name="Головний", slug="m1", price=Decimal("100"))
        Product.objects.create(category=b, name="Сусід", slug="m2", price=Decimal("120"))
        from . import recommendations
        self.assertEqual([p.name for p in recommendations.similar(main)], ["Сусід"])

    def test_product_page_renders_both_blocks(self):
        self.order(self.main, self.mug)
        r = self.client.get(self.main.get_absolute_url())
        self.assertContains(r, "З цим товаром купують")
        self.assertContains(r, "Кружка")
        self.assertContains(r, "Схожі товари")
        self.assertEqual([p.name for p in r.context["bought_together"]], ["Кружка"])
        self.assertNotIn(self.main, list(r.context["related"]))
