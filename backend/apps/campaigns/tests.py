"""Regresión #5243: tope de tamaño del cuerpo HTML de campaña (512 KB)."""
from django.test import SimpleTestCase

from apps.campaigns.serializers import CampaignSerializer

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
