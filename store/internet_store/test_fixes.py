"""Регресійні тести: захоплення акаунта, ліміти листів і входу, гонки, склад, токени, media, API-оформлення."""
import re
from datetime import timedelta
from decimal import Decimal
from io import BytesIO
from unittest import mock

from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.utils import timezone
from PIL import Image
from rest_framework.authtoken.models import Token

from .models import (Category, Order, PendingRegistration, Product, ProductVariant, PromoCode, Review,
                     ReviewPhoto)

DELIVERY = {"name": "Іван", "phone": "+380501112233", "city": "Київ", "address": "1"}


class Base(TestCase):
    def setUp(self):
        cache.clear()
        category = Category.objects.create(name="c", slug="c")
        self.product = Product.objects.create(category=category, name="p", slug="p", price=100)
        self.variant = ProductVariant.objects.create(product=self.product, size="42", stock=5)

    def tearDown(self):
        cache.clear()

    def add(self, client, qty):
        client.post(f"/cart/add/{self.product.pk}/", {"variant": self.variant.pk, "quantity": qty})

    def stock(self):
        self.variant.refresh_from_db()
        return self.variant.stock


class RegistrationTests(Base):
    def register(self, client, password):
        return client.post("/account/register/", {
            "first_name": "Іван", "last_name": "Петренко", "email": "victim@example.com",
            "password1": password, "password2": password})

    def age(self):
        PendingRegistration.objects.update(sent_at=timezone.now() - timedelta(seconds=61))

    def test_stranger_cannot_change_pending_password(self):
        victim, stranger = Client(), Client()
        self.register(victim, "Victim-pass-2345")
        code = re.search(r"\d{6}", mail.outbox[-1].subject).group()
        self.register(stranger, "Stranger-pass-2345")
        victim.post("/account/register/verify/", {"code": code})
        user = User.objects.get(email="victim@example.com")
        self.assertTrue(user.check_password("Victim-pass-2345"))
        self.assertFalse(PendingRegistration.objects.exists())

    def test_restarting_does_not_reset_mail_limits(self):
        client = Client()
        for _ in range(10):
            self.register(client, "Some-pass-23456")
            client.post("/account/register/cancel/")
        self.assertEqual(len(mail.outbox), 1)  # пауза між листами
        for _ in range(10):
            self.age()
            self.register(client, "Some-pass-23456")
            client.post("/account/register/cancel/")
        self.assertEqual(len(mail.outbox), 5)  # добовий ліміт


class LoginLimitTests(Base):
    def setUp(self):
        super().setUp()
        User.objects.create_user("u@example.com", "u@example.com", "Right-pass-2345")

    def login(self, password, **extra):
        return Client().post("/account/login/", {"username": "u@example.com", "password": password}, **extra)

    def test_blocked_after_five_failures(self):
        for _ in range(5):
            self.login("bad")
        r = self.login("Right-pass-2345")
        self.assertContains(r, "Забагато невдалих спроб")
        api = Client().post("/api/auth/token/", {"username": "u@example.com", "password": "Right-pass-2345"})
        self.assertEqual(api.status_code, 400)

    def test_other_address_is_not_blocked(self):
        for _ in range(5):
            self.login("bad")
        self.assertEqual(self.login("Right-pass-2345", REMOTE_ADDR="10.0.0.9").status_code, 302)


class TokenTests(Base):
    def setUp(self):
        super().setUp()
        self.user = User.objects.create_user("u@example.com", "u@example.com", "Right-pass-2345")

    def issue(self):
        return Client().post("/api/auth/token/", {"username": "u@example.com", "password": "Right-pass-2345"}).json()["token"]

    def orders(self, token):
        return Client().get("/api/orders/", HTTP_AUTHORIZATION=f"Token {token}").status_code

    def test_password_change_revokes_token(self):
        token = self.issue()
        self.user.first_name = "x"
        self.user.save()
        self.assertEqual(self.orders(token), 200)
        self.user.set_password("Other-pass-2345")
        self.user.save()
        self.assertEqual(self.orders(token), 403)

    def test_expired_token_is_replaced(self):
        old = self.issue()
        Token.objects.update(created=timezone.now() - timedelta(days=31))
        self.assertEqual(self.orders(old), 403)
        new = self.issue()
        self.assertNotEqual(old, new)
        self.assertEqual(self.orders(new), 200)


class OrderStockTests(Base):
    def order(self, qty=2):
        client = Client()
        self.add(client, qty)
        client.post("/checkout/", DELIVERY)
        return Order.objects.latest("pk")

    def test_reopen_takes_stock_again(self):
        order = self.order()
        for status in ("canceled", "new", "canceled"):
            order.status = status
            order.save()
        self.assertEqual(self.stock(), 5)

    def test_reopen_without_stock_is_refused(self):
        order = self.order()
        order.status = "canceled"
        order.save()
        ProductVariant.objects.update(stock=1)
        order.status = "new"
        with self.assertRaises(ValidationError):
            order.full_clean()
        with self.assertRaises(ValidationError):
            order.save()
        self.assertEqual(self.stock(), 1)

    def test_cancel_command_does_not_erase_payment(self):
        order = Order.objects.create(total=100, payment_method="online", **DELIVERY)
        Order.objects.update(created=timezone.now() - timedelta(hours=2))
        # оплата комітиться між вибіркою списку та блокуванням рядка
        manager = type(Order.objects.all())
        real = manager.select_for_update

        def locked(qs, *args, **kwargs):
            Order.objects.filter(pk=order.pk).update(payment_status="paid")
            return real(qs, *args, **kwargs)

        with mock.patch.object(manager, "select_for_update", locked):
            call_command("cancel_unpaid_orders", stdout=mock.MagicMock())
        order.refresh_from_db()
        self.assertEqual((order.status, order.payment_status), ("new", "paid"))

    def test_removed_item_blocks_silent_checkout(self):
        other = Product.objects.create(category=self.product.category, name="q", slug="q", price=50)
        client = Client()
        self.add(client, 1)
        client.post(f"/cart/add/{other.pk}/", {"quantity": 1})
        Product.objects.filter(pk=other.pk).update(is_active=False)
        self.assertRedirects(client.post("/checkout/", DELIVERY), "/cart/")
        self.assertFalse(Order.objects.exists())


class ApiCheckoutTests(Base):
    def checkout(self, **extra):
        client = Client()
        client.post("/api/cart/items/", {"product": self.product.pk, "variant": self.variant.pk, "quantity": 2})
        return client.post("/api/checkout/", {**DELIVERY, **extra})

    def test_promo_code(self):
        PromoCode.objects.create(code="TEN", value=Decimal("10"))
        r = self.checkout(promo_code="ten")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual((r.json()["total"], r.json()["discount"]), ("180.00", "20.00"))

    def test_unknown_promo_code(self):
        self.assertEqual(self.checkout(promo_code="NOPE").status_code, 400)
        self.assertFalse(Order.objects.exists())

    @override_settings(LIQPAY_PUBLIC_KEY="pub", LIQPAY_PRIVATE_KEY="priv")
    def test_online_payment(self):
        body = self.checkout(payment_method="online").json()
        self.assertEqual(body["payment_status"], "pending")
        self.assertEqual(set(body["payment"]["fields"]), {"data", "signature"})

    @override_settings(LIQPAY_PUBLIC_KEY="", LIQPAY_PRIVATE_KEY="")
    def test_online_payment_disabled(self):
        self.assertEqual(self.checkout(payment_method="online").status_code, 400)


class MediaTests(Base):
    def test_unapproved_review_photo_is_hidden(self):
        buf = BytesIO()
        Image.new("RGB", (10, 10)).save(buf, "PNG")
        review = Review.objects.create(product=self.product, name="n", rating=5, text="text")
        photo = ReviewPhoto.objects.create(review=review, image=SimpleUploadedFile("a.png", buf.getvalue()))
        self.addCleanup(review.delete)
        url = photo.image.url
        self.assertEqual(Client().get(url).status_code, 404)
        self.assertEqual(Client().get(url.replace("/media/", "/media/./")).status_code, 404)
        staff = Client()
        staff.force_login(User.objects.create_user("s", password="x", is_staff=True))
        self.assertEqual(staff.get(url).status_code, 200)
        ReviewPhoto.objects.update(is_approved=True)
        self.assertEqual(Client().get(url).status_code, 200)
