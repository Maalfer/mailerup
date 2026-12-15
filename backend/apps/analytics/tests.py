import os
import tempfile

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings

from apps.analytics.bounce_processing import process_bounce_mailbox
from apps.analytics.models import EmailBounce, EmailUnsubscribe
from apps.analytics.views import make_unsubscribe_token
from apps.automations.models import (
    Automation, AutomationEnrollment, AutomationSend, AutomationStep,
)
from apps.campaigns.models import Campaign, CampaignSend
from apps.subscribers.models import Subscriber, SubscriberList

User = get_user_model()


def _write_dsn(maildir, filename, recipient, message_id=None, status="5.1.1"):
    """DSN RFC 3464 mínimo con el mensaje original devuelto (cuando se da
    message_id), tal como lo generan los MTA al rebotar un correo saliente."""
    returned = ""
    if message_id is not None:
        returned = (
            "--BND\n"
            "Content-Type: message/rfc822\n"
            "\n"
            f"Message-ID: {message_id}\n"
            "From: sender@example.com\n"
            "Subject: prueba\n"
            "\n"
            "cuerpo\n"
        )
    raw = (
        "From: MAILER-DAEMON@example.com\n"
        "To: bounces@example.com\n"
        "Subject: Delivery Status Notification (Failure)\n"
        'Content-Type: multipart/report; report-type=delivery-status; boundary="BND"\n'
        "\n"
        "--BND\n"
        "Content-Type: text/plain\n"
        "\n"
        "Delivery failed\n"
        "\n"
        "--BND\n"
        "Content-Type: message/delivery-status\n"
        "\n"
        "Reporting-MTA: dns; mx.example.com\n"
        "\n"
        f"Final-Recipient: rfc822; {recipient}\n"
        "Action: failed\n"
        f"Status: {status}\n"
        "Diagnostic-Code: smtp; 550 5.1.1 User unknown\n"
        "\n"
        + returned +
        "--BND--\n"
    )
    path = os.path.join(maildir, "new", filename)
    with open(path, "wb") as fh:
        fh.write(raw.encode())
    return path


class BounceCorrelationTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.maildir = self.tmp.name
        os.makedirs(os.path.join(self.maildir, "new"))
        os.makedirs(os.path.join(self.maildir, "cur"))
        self.user = User.objects.create_user(
            email="admin@example.com", username="admin", password="x", is_staff=True
        )
        victim_list_a = SubscriberList.objects.create(user=self.user, name="A")
        victim_list_b = SubscriberList.objects.create(user=self.user, name="B")
        control_list = SubscriberList.objects.create(user=self.user, name="C")
        self.victim_a = Subscriber.objects.create(
            list=victim_list_a, email="victim@example.com"
        )
        self.victim_b = Subscriber.objects.create(
            list=victim_list_b, email="victim@example.com"
        )
        self.control = Subscriber.objects.create(
            list=control_list, email="control@example.com"
        )
        self.campaign = Campaign.objects.create(
            user=self.user,
            name="Campaña",
            subject="Asunto",
            html_content="<p>hola</p>",
        )

    def _make_send(self, subscriber, message_id):
        CampaignSend.objects.create(
            campaign=self.campaign,
            subscriber=subscriber,
            provider_message_id=message_id,
        )

    @override_settings()
    def test_forged_dsn_without_message_id_is_discarded_even_with_prior_send(self):
        self._make_send(self.victim_a, "<real-1@example.com>")
        _write_dsn(self.maildir, "forged-1", "victim@example.com")
        with override_settings(BOUNCE_MAILDIR_PATH=self.maildir):
            self.assertEqual(process_bounce_mailbox(), 0)
        self.victim_a.refresh_from_db()
        self.victim_b.refresh_from_db()
        self.assertEqual(self.victim_a.status, "active")
        self.assertEqual(self.victim_b.status, "active")
        self.assertEqual(EmailBounce.objects.count(), 0)

    @override_settings()
    def test_forged_dsn_with_unknown_message_id_is_discarded(self):
        self._make_send(self.victim_a, "<real-1@example.com>")
        _write_dsn(self.maildir, "forged-2", "victim@example.com", "<forged@example.com>")
        with override_settings(BOUNCE_MAILDIR_PATH=self.maildir):
            self.assertEqual(process_bounce_mailbox(), 0)
        self.victim_a.refresh_from_db()
        self.assertEqual(self.victim_a.status, "active")
        self.assertEqual(EmailBounce.objects.count(), 0)

    @override_settings()
    def test_real_dsn_with_matching_message_id_bounces_all_lists(self):
        self._make_send(self.victim_a, "<real-1@example.com>")
        _write_dsn(self.maildir, "real-1", "victim@example.com", "<real-1@example.com>")
        with override_settings(BOUNCE_MAILDIR_PATH=self.maildir):
            self.assertEqual(process_bounce_mailbox(), 1)
        self.victim_a.refresh_from_db()
        self.victim_b.refresh_from_db()
        self.control.refresh_from_db()
        self.assertEqual(self.victim_a.status, "bounced")
        self.assertEqual(self.victim_b.status, "bounced")
        self.assertEqual(self.control.status, "active")
        self.assertEqual(EmailBounce.objects.count(), 1)

    @override_settings()
    def test_real_dsn_for_automation_send_is_correlated(self):
        automation = Automation.objects.create(user=self.user, name="Bienvenida")
        step = AutomationStep.objects.create(
            automation=automation, order=1, subject="Hola", html_content="<p>hola</p>"
        )
        enrollment = AutomationEnrollment.objects.create(
            automation=automation, subscriber=self.victim_a
        )
        AutomationSend.objects.create(
            enrollment=enrollment,
            step=step,
            provider_message_id="<auto-1@example.com>",
        )
        _write_dsn(self.maildir, "auto-1", "victim@example.com", "<auto-1@example.com>")
        with override_settings(BOUNCE_MAILDIR_PATH=self.maildir):
            self.assertEqual(process_bounce_mailbox(), 1)
        self.victim_a.refresh_from_db()
        self.victim_b.refresh_from_db()
        self.assertEqual(self.victim_a.status, "bounced")
        self.assertEqual(self.victim_b.status, "bounced")
        bounce = EmailBounce.objects.get()
        self.assertIsNone(bounce.campaign)


class GlobalUnsubscribeTests(TestCase):
    """La baja (enlace / one-click) debe ser global por email: una misma
    dirección puede existir en varias listas y el opt-out debe aplicarse a
    todas, no solo a la fila del token (CWE-840)."""

    def setUp(self):
        self.user = User.objects.create_user(
            email="owner@example.com", username="owner", password="x", is_staff=True
        )
        self.list_a = SubscriberList.objects.create(user=self.user, name="A")
        self.list_b = SubscriberList.objects.create(user=self.user, name="B")
        self.other_list = SubscriberList.objects.create(user=self.user, name="C")
        self.victim_a = Subscriber.objects.create(list=self.list_a, email="victim@example.com")
        self.victim_b = Subscriber.objects.create(list=self.list_b, email="victim@example.com")
        self.control = Subscriber.objects.create(list=self.list_a, email="control@example.com")
        self.client = Client()

    def test_unsubscribe_link_marks_all_rows_for_same_email(self):
        token = make_unsubscribe_token(self.victim_a.id)
        r = self.client.get(f"/u/{token}/")
        self.assertEqual(r.status_code, 200)

        self.victim_a.refresh_from_db()
        self.victim_b.refresh_from_db()
        self.control.refresh_from_db()
        self.assertEqual(self.victim_a.status, "unsubscribed")
        self.assertEqual(self.victim_b.status, "unsubscribed")
        self.assertIsNotNone(self.victim_a.unsubscribed_at)
        self.assertIsNotNone(self.victim_b.unsubscribed_at)
        self.assertEqual(self.control.status, "active")

    def test_one_click_post_marks_all_rows_for_same_email(self):
        token = make_unsubscribe_token(self.victim_b.id)
        r = self.client.post(f"/u/{token}/", data="List-Unsubscribe=One-Click",
                             content_type="application/x-www-form-urlencoded")
        self.assertEqual(r.status_code, 200)

        self.victim_a.refresh_from_db()
        self.victim_b.refresh_from_db()
        self.assertEqual(self.victim_a.status, "unsubscribed")
        self.assertEqual(self.victim_b.status, "unsubscribed")

    def test_unsubscribe_cancels_automations_for_all_rows(self):
        automation = Automation.objects.create(user=self.user, name="Seq", is_active=True)
        step = AutomationStep.objects.create(
            automation=automation, order=1, subject="s", html_content="<p>h</p>",
            delay_amount=0, delay_unit="minutes",
        )
        e_a = AutomationEnrollment.objects.create(automation=automation, subscriber=self.victim_a)
        e_b = AutomationEnrollment.objects.create(automation=automation, subscriber=self.victim_b)
        e_ctrl = AutomationEnrollment.objects.create(automation=automation, subscriber=self.control)

        token = make_unsubscribe_token(self.victim_a.id)
        self.client.get(f"/u/{token}/")

        e_a.refresh_from_db()
        e_b.refresh_from_db()
        e_ctrl.refresh_from_db()
        self.assertEqual(e_a.status, "cancelled")
        self.assertEqual(e_b.status, "cancelled")
        self.assertEqual(e_ctrl.status, "active")

    def test_unsubscribe_creates_single_record_for_clicked_campaign(self):
        campaign = Campaign.objects.create(
            user=self.user, name="C", subject="S", html_content="<p>x</p>",
        )
        token = make_unsubscribe_token(self.victim_a.id, campaign.id)
        self.client.get(f"/u/{token}/")
        self.assertEqual(EmailUnsubscribe.objects.filter(campaign=campaign).count(), 1)

    def test_send_to_all_excludes_globally_unsubscribed_email(self):
        # Defensa en profundidad: aunque existiera una fila activa residual, no
        # debe seleccionarse si el email está dado de baja en otra lista.
        self.victim_a.status = "unsubscribed"
        self.victim_a.unsubscribed_at = self.victim_a.subscribed_at
        self.victim_a.save(update_fields=["status", "unsubscribed_at"])
        # victim_b queda "active" simulando inconsistencia legacy

        campaign = Campaign.objects.create(
            user=self.user, name="All", subject="S", html_content="<p>x</p>",
            send_to_all=True, status="sending",
        )
        from apps.campaigns.tasks import _pending_subscribers
        pending = list(_pending_subscribers(campaign))
        emails = [s.email for s in pending]
        self.assertNotIn("victim@example.com", emails)
        self.assertIn("control@example.com", emails)
