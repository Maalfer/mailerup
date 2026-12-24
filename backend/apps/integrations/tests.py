from django.test import SimpleTestCase

from apps.integrations.email_sender import html_to_text


class HtmlToTextTests(SimpleTestCase):
    def test_enlaces_y_entidades(self):
        t = html_to_text('<p>Hola&nbsp;<b>Ana</b></p><a href="https://x.es/c?a=1&amp;b=2">Ver</a>')
        self.assertIn("Hola", t)
        self.assertIn("Ver (https://x.es/c?a=1&b=2)", t)

    def test_preheader_oculto_no_aparece(self):
        t = html_to_text('<div style="display:none;max-height:0">RELLENO</div><p>Cuerpo</p>')
        self.assertNotIn("RELLENO", t)
        self.assertIn("Cuerpo", t)

    def test_vacio(self):
        self.assertEqual(html_to_text(""), "")

    def test_reuchos_style_sin_cerrar_es_lineal(self):
        """Regresión #5243 (ReDoS): N aperturas <style> sin cerrar no pueden
        costar O(N²) — antes, 60.000 tags congelaban la instancia ~109 s.
        Con <style> sin cerrar el resto del cuerpo se oculta (semántica HTML,
        igual que un navegador); send() tiene fallback para el text vacío."""
        import time
        body = "<style>" * 60000 + "Cuerpo visible"
        t0 = time.monotonic()
        t = html_to_text(body)
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 1.0, f"html_to_text tardó {elapsed:.2f}s (cuadrático?)")
        self.assertNotIn("Cuerpo visible", t)

    def test_style_cerrado_se_elimina_con_su_contenido(self):
        t = html_to_text('<style>p{color:red}</style><p>Cuerpo visible</p>')
        self.assertNotIn("color:red", t)
        self.assertIn("Cuerpo visible", t)

    def test_head_y_script_se_elimina_con_su_contenido(self):
        t = html_to_text('<html><head><title>X</title></head><body>'
                         '<script>alert("s")</script><p>Visible</p></body></html>')
        self.assertNotIn("alert", t)
        self.assertNotIn("X", t)
        self.assertIn("Visible", t)

    def test_enlace_mailto_y_ancla_sin_url(self):
        t = html_to_text('<a href="mailto:a@b.c">Escribe</a> <a href="#sec">Baja</a> '
                         '<a href="https://ok.es">Ir</a>')
        self.assertIn("Escribe", t)
        self.assertNotIn("mailto", t)
        self.assertNotIn("#sec", t)
        self.assertIn("Ir (https://ok.es)", t)
