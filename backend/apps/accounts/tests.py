from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from apps.accounts.models import ApiKey, PROVIDER_CHOICES
from apps.accounts.views import PROVIDER_PRESETS
from apps.integrations.email_sender import NullSender, SMTPSender, get_sender

User = get_user_model()


class SmtpOnlyTests(TestCase):
    """MailerUp envía solo por SMTP: no hay integraciones por API."""

    def setUp(self):
        self.admin = User.objects.create_user(
            email="admin@example.com", username="admin", password="x", is_staff=True
        )

    def test_no_api_providers_in_choices_or_presets(self):
        keys = {k for k, _ in PROVIDER_CHOICES}
        self.assertNotIn("brevo", keys)
        self.assertNotIn("sendgrid", keys)
        self.assertEqual(set(PROVIDER_PRESETS), keys)
        self.assertNotIn("api", {p["kind"] for p in PROVIDER_PRESETS.values()})

    def test_user_model_has_no_api_key_fields(self):
        names = {f.name for f in User._meta.get_fields()}
        self.assertNotIn("brevo_api_key", names)
        self.assertNotIn("sendgrid_api_key", names)

    def test_me_endpoint_does_not_expose_api_key_fields(self):
        client = APIClient()
        client.force_authenticate(self.admin)
        data = client.get("/api/auth/me/").json()
        self.assertFalse([k for k in data if "brevo" in k or "sendgrid" in k])
        self.assertNotIn("smtp_password", data)

    def test_local_provider_does_not_send(self):
        self.admin.email_provider = "local"
        self.assertIsInstance(get_sender(self.admin), NullSender)

    def test_smtp_provider_builds_smtp_sender_from_db_fields(self):
        self.admin.email_provider = "smtp_generic"
        self.admin.smtp_host = "smtp.example.com"
        self.admin.smtp_user = "a@example.com"
        self.admin.smtp_password = "pw"
        sender = get_sender(self.admin)
        # Las credenciales pueden venir del .env (si existe) o de la BD; en ambos
        # casos el remitente debe ser SMTP, nunca una API.
        self.assertIsInstance(sender, SMTPSender)


class AdminUserHierarchyTests(TestCase):
    """Regresión: un admin de producto (is_staff, sin is_superuser) no puede
    tomar la cuenta del superusuario de instalación ni fijar contraseñas sin
    probar la suya. Ver informe CWE-620/CWE-269 (staff -> superuser)."""

    ROOT_PW = "RootPass12345!"
    STAFF_PW = "StaffPass12345!"
    PLAIN_PW = "PlainPass12345!"

    def setUp(self):
        self.root = User.objects.create_superuser(
            email="root@example.com", username="root", password=self.ROOT_PW)
        self.staff = User.objects.create_user(
            email="staff@example.com", username="staff", password=self.STAFF_PW, is_staff=True)
        self.plain = User.objects.create_user(
            email="plain@example.com", username="plain", password=self.PLAIN_PW)
        self.assertTrue(self.root.is_superuser)
        self.assertTrue(self.staff.is_staff)
        self.assertFalse(self.staff.is_superuser)

    def as_staff(self):
        client = APIClient()
        client.force_authenticate(self.staff)
        return client

    def as_root(self):
        client = APIClient()
        client.force_authenticate(self.root)
        return client

    # --- la cadena reportada, cerrada -------------------------------------
    def test_staff_cannot_reset_superuser_password_without_current(self):
        r = self.as_staff().patch(f"/api/auth/users/{self.root.id}/",
                                  {"password": "PwnedPass12345!"}, format="json")
        self.assertEqual(r.status_code, 403)
        self.root.refresh_from_db()
        self.assertTrue(self.root.check_password(self.ROOT_PW))

    def test_staff_cannot_reset_superuser_password_even_with_own_current(self):
        r = self.as_staff().patch(f"/api/auth/users/{self.root.id}/",
                                  {"password": "PwnedPass12345!",
                                   "current_password": self.STAFF_PW}, format="json")
        self.assertEqual(r.status_code, 403)
        self.root.refresh_from_db()
        self.assertTrue(self.root.check_password(self.ROOT_PW))

    def test_staff_cannot_modify_superuser_at_all(self):
        r = self.as_staff().patch(f"/api/auth/users/{self.root.id}/",
                                  {"email": "evil@example.com", "is_admin": False}, format="json")
        self.assertEqual(r.status_code, 403)
        self.root.refresh_from_db()
        self.assertEqual(self.root.email, "root@example.com")
        self.assertTrue(self.root.is_staff)

    def test_staff_cannot_delete_superuser(self):
        r = self.as_staff().delete(f"/api/auth/users/{self.root.id}/")
        self.assertEqual(r.status_code, 403)
        self.assertTrue(User.objects.filter(id=self.root.id).exists())

    def test_staff_cannot_grant_superuser_via_product_api(self):
        r = self.as_staff().patch(f"/api/auth/users/{self.plain.id}/",
                                  {"is_superuser": True}, format="json")
        self.assertEqual(r.status_code, 200)  # campo fuera del serializer: ignorado
        self.plain.refresh_from_db()
        self.assertFalse(self.plain.is_superuser)

    # --- contraseña ajena/propia: exige la del actor ------------------------
    def test_password_change_requires_actor_current_password(self):
        client = self.as_staff()
        r = client.patch(f"/api/auth/users/{self.plain.id}/",
                         {"password": "NewPlainPass123!"}, format="json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("current_password", r.json())

        r = client.patch(f"/api/auth/users/{self.plain.id}/",
                         {"password": "NewPlainPass123!", "current_password": "wrong"},
                         format="json")
        self.assertEqual(r.status_code, 400)

        self.plain.refresh_from_db()
        self.assertTrue(self.plain.check_password(self.PLAIN_PW))

    def test_password_change_with_correct_actor_current_password(self):
        r = self.as_staff().patch(f"/api/auth/users/{self.plain.id}/",
                                  {"password": "NewPlainPass123!",
                                   "current_password": self.STAFF_PW}, format="json")
        self.assertEqual(r.status_code, 200)
        self.plain.refresh_from_db()
        self.assertTrue(self.plain.check_password("NewPlainPass123!"))

    def test_staff_own_password_change_requires_current(self):
        client = self.as_staff()
        r = client.patch(f"/api/auth/users/{self.staff.id}/",
                         {"password": "NewStaffPass123!"}, format="json")
        self.assertEqual(r.status_code, 400)
        r = client.patch(f"/api/auth/users/{self.staff.id}/",
                         {"password": "NewStaffPass123!", "current_password": self.STAFF_PW},
                         format="json")
        self.assertEqual(r.status_code, 200)
        self.staff.refresh_from_db()
        self.assertTrue(self.staff.check_password("NewStaffPass123!"))

    # --- flujos legítimos que no se rompen ----------------------------------
    def test_superuser_can_reset_staff_password_without_current(self):
        # Paridad con el admin de Django: el dueño (superuser) recupera cuentas.
        r = self.as_root().patch(f"/api/auth/users/{self.staff.id}/",
                                 {"password": "Recovered12345!"}, format="json")
        self.assertEqual(r.status_code, 200)
        self.staff.refresh_from_db()
        self.assertTrue(self.staff.check_password("Recovered12345!"))

    def test_staff_can_still_promote_and_edit_non_superusers(self):
        r = self.as_staff().patch(f"/api/auth/users/{self.plain.id}/",
                                  {"is_admin": True, "username": "plain2"}, format="json")
        self.assertEqual(r.status_code, 200)
        self.plain.refresh_from_db()
        self.assertTrue(self.plain.is_staff)
        self.assertEqual(self.plain.username, "plain2")


class ApiKeyAuthenticationTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email="owner@example.com", username="owner", password="x", is_staff=True
        )
        self.client = APIClient()

    def _make_key(self, user, name="test"):
        # Las claves se crean vía API con created_by (contrato desde #5244):
        # sin creador, ApiKeyAuthentication rechaza fail-closed.
        key, raw = ApiKey.generate(user=user, name=name, created_by=user)
        return key, raw

    def test_api_key_rejected_when_owner_inactive(self):
        _, raw = self._make_key(self.user)
        # Baseline: active owner -> key works.
        r = self.client.get("/api/campaigns/", HTTP_AUTHORIZATION=f"Bearer {raw}")
        self.assertEqual(r.status_code, 200)

        # Deactivate the owner account.
        self.user.is_active = False
        self.user.save(update_fields=["is_active"])

        # Same identity as JWT: disabling the account must cut API key access too.
        r = self.client.get("/api/campaigns/", HTTP_AUTHORIZATION=f"Bearer {raw}")
        self.assertEqual(r.status_code, 401)

    def test_revoked_api_key_still_rejected(self):
        key, raw = self._make_key(self.user)
        key.is_active = False
        key.save(update_fields=["is_active"])
        r = self.client.get("/api/campaigns/", HTTP_AUTHORIZATION=f"Bearer {raw}")
        self.assertEqual(r.status_code, 401)


class EnvFileInjectionTests(TestCase):
    def test_update_env_rejects_unicode_line_separators(self):
        # splitlines() reconoce separadores Unicode que un filtro \n/\r no ve.
        bad_values = [
            "smtp.example.com\u2028SECRET_KEY=pwned",
            "smtp.example.com\u2029SECRET_KEY=pwned",
            "smtp.example.com\x0bSECRET_KEY=pwned",
            "smtp.example.com\x0cSECRET_KEY=pwned",
            "smtp.example.com\x1cSECRET_KEY=pwned",
            "smtp.example.com\x1dSECRET_KEY=pwned",
            "smtp.example.com\x1eSECRET_KEY=pwned",
            "smtp.example.com\x85SECRET_KEY=pwned",
            "smtp.example.com\nSECRET_KEY=pwned",
            "smtp.example.com\rSECRET_KEY=pwned",
            "ok\n",
        ]
        from apps.accounts.env_file import update_env
        for val in bad_values:
            with self.assertRaises(ValueError, msg=repr(val)):
                update_env({"SMTP_HOST": val})

    def test_update_env_accepts_normal_value_and_writes_file(self):
        import tempfile, os
        from pathlib import Path
        from apps.accounts import env_file

        with tempfile.TemporaryDirectory() as td:
            env_path = Path(td) / ".env"
            original = env_file.ENV_PATH
            env_file.ENV_PATH = env_path
            old = os.environ.get("SMTP_HOST")
            try:
                env_file.update_env({"SMTP_HOST": "smtp.example.com"})
                content = env_path.read_text()
                self.assertIn("SMTP_HOST='smtp.example.com'", content)
                self.assertEqual(os.environ.get("SMTP_HOST"), "smtp.example.com")
            finally:
                env_file.ENV_PATH = original
                if old is None:
                    os.environ.pop("SMTP_HOST", None)
                else:
                    os.environ["SMTP_HOST"] = old

    def test_update_env_rejects_single_quote(self):
        from apps.accounts.env_file import update_env
        with self.assertRaises(ValueError):
            update_env({"SMTP_PASSWORD": "pa'ss"})


class OffboardingApiKeyTests(TestCase):
    """Regresión #5244: la clave de un administrador de producto muere con su
    cuenta (borrado, desactivación o descenso a no-admin), aunque el dueño de
    los datos (el superusuario compartido) siga activo — e2e25e8 solo miraba
    key.user.is_active, que es siempre el superusuario."""

    def setUp(self):
        self.superuser = User.objects.create_user(
            email="root@lab.local", username="root", password="x",
            is_staff=True, is_superuser=True,
        )
        self.product_admin = User.objects.create_user(
            email="pm@lab.local", username="pm", password="x", is_staff=True
        )
        self.client = APIClient()

    def _create_key_as(self, user):
        self.client.force_authenticate(user)
        r = self.client.post("/api/auth/api-keys/", {"name": "Landing page"}, format="json")
        self.assertEqual(r.status_code, 201)
        return r.json()["key"], r.json()["id"]

    def _use_key(self, raw):
        self.client.force_authenticate(user=None)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {raw}")
        return self.client.get("/api/campaigns/")

    def test_clave_creada_por_pm_trae_creador_y_funciona(self):
        raw, key_id = self._create_key_as(self.product_admin)
        r = self._use_key(raw)
        self.assertEqual(r.status_code, 200)
        self.client.force_authenticate(self.superuser)
        listing = self.client.get("/api/auth/api-keys/").json()
        results = listing["results"] if isinstance(listing, dict) else listing
        by_id = {k["id"]: k for k in results}
        self.assertEqual(by_id[key_id]["created_by_email"], "pm@lab.local")

    def test_borrar_al_creador_revoca_la_clave(self):
        raw, _ = self._create_key_as(self.product_admin)
        self.assertEqual(self._use_key(raw).status_code, 200)
        self.client.force_authenticate(self.superuser)
        self.assertEqual(
            self.client.delete(f"/api/auth/users/{self.product_admin.id}/").status_code, 204,
        )
        self.assertFalse(ApiKey.objects.filter(created_by=self.product_admin).exists())
        self.assertEqual(self._use_key(raw).status_code, 401)

    def test_desactivar_al_creador_revoca_la_clave(self):
        raw, _ = self._create_key_as(self.product_admin)
        # AdminUserSerializer no expone is_active (contrato del producto):
        # la desactivación real es ORM/Gestión de usuarios con su propio flujo.
        self.product_admin.is_active = False
        self.product_admin.save(update_fields=["is_active"])
        self.assertEqual(self._use_key(raw).status_code, 401)

    def test_quitar_rol_admin_al_creador_revoca_la_clave(self):
        raw, _ = self._create_key_as(self.product_admin)
        self.client.force_authenticate(self.superuser)
        self.client.patch(
            f"/api/auth/users/{self.product_admin.id}/",
            {"is_admin": False}, format="json",
        )
        self.assertEqual(self._use_key(raw).status_code, 401)

    def test_clave_del_superusuario_no_se_ve_afectada(self):
        raw, _ = self._create_key_as(self.superuser)
        self.assertEqual(self._use_key(raw).status_code, 200)

    def test_clave_sin_creador_rechazada_fail_closed(self):
        key, raw = ApiKey.generate(user=self.superuser, name="legacy")
        ApiKey.objects.filter(pk=key.pk).update(created_by=None)
        key.refresh_from_db()
        self.assertIsNone(key.created_by)
        self.assertEqual(self._use_key(raw).status_code, 401)
