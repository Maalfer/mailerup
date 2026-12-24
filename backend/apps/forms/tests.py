import time

from django.contrib.auth import get_user_model
from django.core import signing
from django.test import Client, TestCase
from django.utils import timezone

from apps.analytics.models import EmailBounce
from apps.analytics.views import make_unsubscribe_token
from apps.forms.models import SubscriptionForm
from apps.forms.views import SUBSCRIPTION_CONFIRM_SALT, make_subscription_token
from apps.subscribers.models import Subscriber, SubscriberList

User = get_user_model()


class VerifySubscriptionReactivationTests(TestCase):
    """Un token de confirmación anterior a la baja/rebote no reactiva al
    suscriptor (reapertura del enlace viejo en la bandeja); uno emitido tras
    un alta nueva en el formulario sí —pero SOLO vía el POST explícito del
    titular (el GET muestra la página intermedia, CWE-840)."""

    EMAIL = "person@example.com"

    def setUp(self):
        self.owner = User.objects.create_user(
            email="owner@example.com", username="owner", password="x", is_staff=True)
        self.lst = SubscriberList.objects.create(user=self.owner, name="lista")
        self.form = SubscriptionForm.objects.create(
            user=self.owner, name="f", target_list=self.lst)
        self.client = Client()

    def _confirm(self, token):
        return self.client.get(f"/verify-subscription/{token}/")

    def _confirm_and_unsubscribe(self):
        token = make_subscription_token(self.EMAIL, self.form.id)
        self.assertEqual(self._confirm(token).status_code, 200)
        sub = Subscriber.objects.get(list=self.lst, email=self.EMAIL)
        self.assertEqual(sub.status, "active")
        r = self.client.get(f"/u/{make_unsubscribe_token(sub.id)}/")
        self.assertEqual(r.status_code, 200)
        sub.refresh_from_db()
        self.assertEqual(sub.status, "unsubscribed")
        self.assertIsNotNone(sub.unsubscribed_at)
        return token, sub

    def test_old_token_does_not_reactivate_after_unsubscribe(self):
        token, sub = self._confirm_and_unsubscribe()
        unsub_at = sub.unsubscribed_at
        r = self._confirm(token)  # mismo enlace, reapertura
        self.assertEqual(r.status_code, 200)
        sub.refresh_from_db()
        self.assertEqual(sub.status, "unsubscribed")
        self.assertEqual(sub.unsubscribed_at, unsub_at)

    def test_fresh_token_after_unsubscribe_get_shows_page_post_reactivates(self):
        """Contrato CWE-840: el GET del enlace fresco NO reactiva (muestra la
        página intermedia sin tocar el estado); el POST explícito del titular
        es la única vía que deshace la baja y limpia unsubscribed_at."""
        _, sub = self._confirm_and_unsubscribe()
        time.sleep(0.02)
        fresh = make_subscription_token(self.EMAIL, self.form.id)
        url = f"/verify-subscription/{fresh}/"
        r = self._confirm(fresh)
        self.assertEqual(r.status_code, 200)
        self.assertIn("Reactivar mi suscripción", r.content.decode())
        sub.refresh_from_db()
        self.assertEqual(sub.status, "unsubscribed")
        self.assertIsNotNone(sub.unsubscribed_at)
        r = self.client.post(url)
        self.assertEqual(r.status_code, 200)
        sub.refresh_from_db()
        self.assertEqual(sub.status, "active")
        self.assertIsNone(sub.unsubscribed_at)

    def test_old_token_does_not_reactivate_bounced(self):
        token = make_subscription_token(self.EMAIL, self.form.id)
        self._confirm(token)
        sub = Subscriber.objects.get(list=self.lst, email=self.EMAIL)
        sub.status = "bounced"
        sub.save(update_fields=["status"])
        EmailBounce.objects.create(subscriber=sub, bounce_type="hard", reason="dead")
        self._confirm(token)
        sub.refresh_from_db()
        self.assertEqual(sub.status, "bounced")

    def test_fresh_token_after_hard_bounce_get_shows_page_post_reactivates(self):
        """Igual que la baja: el GET muestra la página de reactivación sin
        tocar el estado; el POST explícito del titular reactiva la dirección."""
        token = make_subscription_token(self.EMAIL, self.form.id)
        self._confirm(token)
        sub = Subscriber.objects.get(list=self.lst, email=self.EMAIL)
        sub.status = "bounced"
        sub.save(update_fields=["status"])
        EmailBounce.objects.create(subscriber=sub, bounce_type="hard", reason="dead")
        time.sleep(0.02)
        fresh = make_subscription_token(self.EMAIL, self.form.id)
        url = f"/verify-subscription/{fresh}/"
        r = self._confirm(fresh)
        self.assertEqual(r.status_code, 200)
        self.assertIn("Reactivar mi suscripción", r.content.decode())
        sub.refresh_from_db()
        self.assertEqual(sub.status, "bounced")
        r = self.client.post(url)
        self.assertEqual(r.status_code, 200)
        sub.refresh_from_db()
        self.assertEqual(sub.status, "active")

    def test_legacy_token_without_iat_does_not_reactivate(self):
        # Tokens emitidos antes de añadir "iat": tratados como antiguos.
        legacy = signing.dumps(
            {"e": self.EMAIL, "f": str(self.form.id), "fn": "", "ln": "", "a": ""},
            salt=SUBSCRIPTION_CONFIRM_SALT, compress=True)
        self._confirm(legacy)  # primer uso: crea y activa (sin cambios)
        sub = Subscriber.objects.get(list=self.lst, email=self.EMAIL)
        self.assertEqual(sub.status, "active")
        sub.status = "unsubscribed"
        sub.unsubscribed_at = timezone.now()
        sub.save(update_fields=["status", "unsubscribed_at"])
        self._confirm(legacy)
        sub.refresh_from_db()
        self.assertEqual(sub.status, "unsubscribed")
