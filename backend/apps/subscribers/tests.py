from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.analytics.models import (
    AutomationEmailClick, AutomationEmailOpen, EmailClick, EmailOpen,
)
from apps.automations.models import Automation, AutomationStep
from apps.campaigns.models import Campaign
from apps.subscribers.models import ScoringCursor, Subscriber, SubscriberList
from apps.subscribers.scoring import run_scoring_tick

User = get_user_model()


class ScoringTickTests(TestCase):
    """run_scoring_tick: la suma campaña+automatización se mantiene, sin
    agregación multi-relación (producto cartesiano A x C, CWE-407)."""

    def setUp(self):
        self.owner = User.objects.create_user(
            email="owner@example.com", username="owner", password="x", is_staff=True)
        self.lst = SubscriberList.objects.create(user=self.owner, name="lista")
        self.sub = Subscriber.objects.create(list=self.lst, email="s@example.com")
        self.campaign = Campaign.objects.create(
            user=self.owner, name="c", subject="s", html_content="<p>x</p>",
            subscriber_list=self.lst, status="sent")
        automation = Automation.objects.create(user=self.owner, name="a")
        self.step = AutomationStep.objects.create(
            automation=automation, order=1, subject="s", html_content="<p>x</p>")

    def _events(self, campaign_opens=0, campaign_clicks=0, auto_opens=0, auto_clicks=0):
        now = timezone.now()
        if campaign_opens:
            EmailOpen.objects.bulk_create([
                EmailOpen(campaign_id=self.campaign.id, subscriber_id=self.sub.id, opened_at=now)
                for _ in range(campaign_opens)])
        if campaign_clicks:
            EmailClick.objects.bulk_create([
                EmailClick(campaign_id=self.campaign.id, subscriber_id=self.sub.id,
                           url="https://example.com/", clicked_at=now)
                for _ in range(campaign_clicks)])
        if auto_opens:
            AutomationEmailOpen.objects.bulk_create([
                AutomationEmailOpen(step_id=self.step.id, subscriber_id=self.sub.id, opened_at=now)
                for _ in range(auto_opens)])
        if auto_clicks:
            AutomationEmailClick.objects.bulk_create([
                AutomationEmailClick(step_id=self.step.id, subscriber_id=self.sub.id,
                                     url="https://example.com/", clicked_at=now)
                for _ in range(auto_clicks)])

    def _reset_cursor(self):
        cursor = ScoringCursor.get_solo()
        cursor.last_run_at = None
        cursor.save(update_fields=["last_run_at"])

    def test_counts_sum_across_campaign_and_automation(self):
        # opens_total = 1 campaña + 1 automatización = 2; clicks_total = 1 -> nivel 3
        self._events(campaign_opens=1, auto_opens=1, campaign_clicks=1)
        self.assertEqual(run_scoring_tick(), 1)
        self.sub.refresh_from_db()
        self.assertEqual(self.sub.awareness_level, 3)

    def test_two_clicks_reach_level_4(self):
        self._events(campaign_clicks=1, auto_clicks=1)
        self.assertEqual(run_scoring_tick(), 1)
        self.sub.refresh_from_db()
        self.assertEqual(self.sub.awareness_level, 4)

    def test_tick_uses_no_multi_relation_distinct_aggregation(self):
        # Regresión CWE-407: ningún COUNT(DISTINCT) sobre joins multivale;
        # el nº de queries del tick es fijo (conteos por relación), no crece
        # con el volumen de eventos del suscriptor.
        self._events(campaign_opens=30, campaign_clicks=30, auto_opens=30, auto_clicks=30)
        self._reset_cursor()
        with CaptureQueriesContext(connection) as ctx:
            run_scoring_tick()
        for query in ctx.captured_queries:
            self.assertNotIn("COUNT(DISTINCT", query["sql"].upper())
        self.assertLessEqual(len(ctx.captured_queries), 15)

    def test_second_tick_without_new_events_is_noop_and_new_clicks_retrigger(self):
        self._events(campaign_opens=3)  # opens>=3 -> nivel 3
        self.assertEqual(run_scoring_tick(), 1)
        self.assertEqual(run_scoring_tick(), 0)
        self._events(campaign_clicks=2)  # evento nuevo tras el cursor -> nivel 4
        self.assertEqual(run_scoring_tick(), 1)
        self.sub.refresh_from_db()
        self.assertEqual(self.sub.awareness_level, 4)
