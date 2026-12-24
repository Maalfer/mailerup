"""Tests de campaigns: poda de CampaignSend (prune_sends) y tope de tamaño
del cuerpo HTML de campaña (512 KB, regresión #5243)."""
from datetime import timedelta
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from apps.campaigns.models import Campaign, CampaignSend
from apps.campaigns.serializers import CampaignSerializer
from apps.subscribers.models import Subscriber, SubscriberList

User = get_user_model()

BASE = {"name": "lab", "subject": "s", "html_content": "<p>Hola</p>"}


class CampaignBodyCapTests(SimpleTestCase):
    def test_cuerpo_normal_valida(self):
        ser = CampaignSerializer(data=dict(BASE))
        self.assertTrue(ser.is_valid(), ser.errors)

    def test_cuerpo_enorme_rechazado(self):
        ser = CampaignSerializer(data={**BASE, "html_content": "<p>" + "a" * 524289})
        self.assertFalse(ser.is_valid())
        self.assertIn("html_content", ser.errors)

    def test_en_el_limite_exacto_valida(self):
        ser = CampaignSerializer(data={**BASE, "html_content": "<p>" + "a" * (524288 - 4)})
        self.assertTrue(ser.is_valid(), ser.errors)


class PruneSendsTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email="admin@example.com", username="admin", password="x", is_staff=True
        )
        lst = SubscriberList.objects.create(user=self.user, name="L")
        self.sub = Subscriber.objects.create(list=lst, email="sub@example.com")
        self.lst = lst

    def _campaign(self, status, sent_days_ago=None):
        c = Campaign.objects.create(
            user=self.user,
            name=f"c-{status}",
            subject="s",
            html_content="<p>x</p>",
            status=status,
        )
        if sent_days_ago is not None:
            Campaign.objects.filter(pk=c.pk).update(
                sent_at=timezone.now() - timedelta(days=sent_days_ago)
            )
        return c

    def _send(self, campaign, days_ago, email=None):
        sub = self.sub
        if email:
            sub = Subscriber.objects.create(list=self.lst, email=email)
        cs = CampaignSend.objects.create(campaign=campaign, subscriber=sub)
        CampaignSend.objects.filter(pk=cs.pk).update(
            sent_at=timezone.now() - timedelta(days=days_ago)
        )
        return cs

    def _run(self, *args):
        out = StringIO()
        call_command("prune_sends", *args, stdout=out)
        return out.getvalue()

    def test_dry_run_no_borra_nada(self):
        c = self._campaign("sent", sent_days_ago=400)
        self._send(c, days_ago=400)
        out = self._run("--months", "12")
        self.assertIn("DRY-RUN", out)
        self.assertEqual(CampaignSend.objects.count(), 1)

    def test_poda_solo_sent_antiguas(self):
        old_sent = self._campaign("sent", sent_days_ago=400)
        self._send(old_sent, days_ago=400)

        recent_sent = self._campaign("sent", sent_days_ago=30)
        self._send(recent_sent, days_ago=30)

        paused = self._campaign("paused", sent_days_ago=400)
        self._send(paused, days_ago=400)

        sending = self._campaign("sending")
        self._send(sending, days_ago=400)

        out = self._run("--months", "12", "--yes")
        self.assertIn("Podadas 1 filas", out)
        # Solo sobrevive el envío reciente; el de la pausada NO se toca.
        self.assertEqual(CampaignSend.objects.count(), 3)
        self.assertTrue(
            CampaignSend.objects.filter(campaign=paused).exists(),
            "las filas de una campaña paused NUNCA se podan (resume depende de ellas)",
        )
        self.assertTrue(CampaignSend.objects.filter(campaign=recent_sent).exists())
        self.assertFalse(CampaignSend.objects.filter(campaign=old_sent).exists())

    def test_campana_sent_reciente_no_se_poda(self):
        c = self._campaign("sent", sent_days_ago=100)
        self._send(c, days_ago=100)
        out = self._run("--months", "12", "--yes")
        self.assertIn("Nada que podar", out)
        self.assertEqual(CampaignSend.objects.count(), 1)
