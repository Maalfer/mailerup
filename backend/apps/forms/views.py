import logging
import re
import time
from django.core import signing
from django.conf import settings
from django.http import HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404
from django.utils.html import escape
from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import SubscriptionForm
from .serializers import SubscriptionFormSerializer

logger = logging.getLogger(__name__)

SUBSCRIPTION_CONFIRM_SALT = "mailerup.subscription.confirm.v1"


def make_subscription_token(email, form_id, first_name="", last_name="", attempt_id=""):
    return signing.dumps(
        {"e": email, "f": str(form_id), "fn": first_name, "ln": last_name,
         "a": str(attempt_id or ""), "iat": time.time()},
        salt=SUBSCRIPTION_CONFIRM_SALT,
        compress=True,
    )


def parse_subscription_token(token, max_age_hours=48):
    return signing.loads(
        token, salt=SUBSCRIPTION_CONFIRM_SALT, max_age=60 * 60 * max_age_hours
    )


# --- Anti-bot del formulario de alta -------------------------------------
# Token firmado que la web pide por JS al cargar. Un bot que hace POST directo
# (sin ejecutar JS) no lo tiene; uno que lo envia de inmediato falla el tiempo minimo.
SUBSCRIBE_TOKEN_SALT = "mailerup.subscribe.antibot.v1"
SUBSCRIBE_MIN_SECONDS = 3
SUBSCRIBE_MAX_SECONDS = 6 * 3600
_SUBSCRIBE_ORIGINS = ("https://elrincondelhacker.es", "https://www.elrincondelhacker.es")


def make_antibot_token():
    return signing.dumps({"t": time.time()}, salt=SUBSCRIBE_TOKEN_SALT)


def antibot_ok(token):
    try:
        data = signing.loads(token or "", salt=SUBSCRIBE_TOKEN_SALT, max_age=SUBSCRIBE_MAX_SECONDS)
        return time.time() - float(data["t"]) >= SUBSCRIBE_MIN_SECONDS
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Shared HTML page template (same style as unsubscribe page)
# ---------------------------------------------------------------------------

FORM_PAGE = """<!doctype html>
<html lang="es"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title>
<style>
body{{font-family:system-ui,-apple-system,sans-serif;background:#f8fafc;color:#0f172a;margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;padding:1rem}}
.card{{background:#fff;border:1px solid #e2e8f0;border-radius:12px;padding:2.5rem;max-width:480px;width:100%;text-align:center}}
h1{{margin:0 0 0.5rem;font-size:1.5rem}}.ico{{font-size:3rem;margin-bottom:0.5rem}}
p{{color:#475569;line-height:1.5;margin:0.5rem 0}}.email{{font-family:monospace;background:#f1f5f9;padding:2px 6px;border-radius:4px}}
.muted{{color:#94a3b8;font-size:.875rem;margin-top:1.5rem}}
</style></head><body><div class="card">{body}</div></body></html>"""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_HEX_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")


def _safe_color(value, default="#2563eb"):
    """Solo se admite un color hex (#rgb / #rrggbb). Cualquier otra cosa
    (controlable por el usuario que crea el formulario) se descarta para que no
    pueda romper el atributo style e inyectar CSS/HTML donde se pegue el embed."""
    value = (value or "").strip()
    return value if _HEX_COLOR_RE.match(value) else default


def _build_embed_html(form, base):
    # title/description/button_text los controla quien crea el formulario y este
    # HTML se incrusta tal cual en sitios externos: escapar para evitar stored XSS.
    color = _safe_color(form.primary_color)
    safe_title = escape(form.title)
    safe_button = escape(form.button_text)
    fields_html = ""
    if form.collect_first_name:
        fields_html += '<div style="margin-bottom:12px"><input type="text" name="first_name" placeholder="Tu nombre" style="width:100%;padding:10px 14px;border:1px solid #d1d5db;border-radius:6px;font-size:14px;box-sizing:border-box" /></div>'
    if form.collect_last_name:
        fields_html += '<div style="margin-bottom:12px"><input type="text" name="last_name" placeholder="Tus apellidos" style="width:100%;padding:10px 14px;border:1px solid #d1d5db;border-radius:6px;font-size:14px;box-sizing:border-box" /></div>'
    desc_html = f'<p style="color:#6b7280;font-size:14px;margin:0 0 16px 0">{escape(form.description)}</p>' if form.description else ""

    return f"""<!-- Mailerup Form: {escape(form.name)} -->
<div style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;background:#fff;border:1px solid #e5e7eb;border-radius:12px;padding:28px;max-width:440px">
  <h3 style="margin:0 0 8px 0;font-size:20px;font-weight:600;color:#111827">{safe_title}</h3>
  {desc_html}
  <form action="{base}/subscribe/{form.id}/" method="post">
    <input type="text" name="website" style="display:none" tabindex="-1" autocomplete="off" />
    {fields_html}
    <div style="margin-bottom:16px">
      <input type="email" name="email" placeholder="tu@email.com" required
             style="width:100%;padding:10px 14px;border:1px solid #d1d5db;border-radius:6px;font-size:14px;box-sizing:border-box" />
    </div>
    <button type="submit"
            style="width:100%;padding:11px 20px;background:{color};color:#fff;border:none;border-radius:6px;font-size:15px;font-weight:500;cursor:pointer">
      {safe_button}
    </button>
  </form>
</div>"""


_FORM_RESOURCES = {
    "secuencia-academia": [
        ("📄 La guía en PDF: la ruta técnica para empezar tu carrera en ciberseguridad", "https://newsletter.elrincondelhacker.es/recurso/ruta-tecnica-ciberseguridad.pdf/"),
        ("🎥 El roadmap en vídeo: cómo empezar de cero en ciberseguridad", "https://youtu.be/yfhxAQ2WIWE"),
    ],
}


def _verification_email_html(form_obj, greeting, verify_url):
    """Returns the HTML body for the double-opt-in verification email.

    `greeting` must already be HTML-escaped by the caller (it embeds the
    unauthenticated subscriber-supplied first_name); form_obj.title and
    primary_color are form-owner-controlled but escaped/validated here too,
    same as _build_embed_html, since this HTML is emailed out verbatim.
    """
    safe_title = escape(form_obj.title)
    color = _safe_color(form_obj.primary_color)
    return f"""<!doctype html>
<html><head><meta charset="utf-8"></head>
<body style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;background:#f8fafc;margin:0;padding:20px">
<div style="max-width:520px;margin:0 auto;background:#fff;border-radius:12px;padding:36px;border:1px solid #e2e8f0">
  <h2 style="margin:0 0 8px;color:#111827">{safe_title}</h2>
  <p style="color:#374151;margin:0 0 24px;line-height:1.6">{greeting} un último paso: confirma tu correo y te envío <strong>el roadmap para empezar en ciberseguridad</strong> (guía en PDF y vídeo) en unos minutos.</p>
  <p style="text-align:center;margin:0 0 24px">
    <a href="{verify_url}" style="display:inline-block;padding:12px 28px;background:{color};color:#fff;text-decoration:none;border-radius:8px;font-weight:600;font-size:15px">
      Confirmar mi correo y recibir el roadmap
    </a>
  </p>
  <p style="color:#6b7280;font-size:13px;margin:0 0 12px;line-height:1.6">Si el botón no funciona, copia y pega este enlace en tu navegador:<br><span style="word-break:break-all;color:#374151">{verify_url}</span></p>
  <p style="color:#6b7280;font-size:13px;margin:0;line-height:1.6">Si no has solicitado esta suscripción, ignora este correo. El enlace caduca en 48 horas. Si después de confirmar no ves el correo, revisa la carpeta de spam o promociones.</p>
</div>
</body></html>"""


def _send_verification_email(form_obj, email, first_name, verify_url):
    from apps.integrations.email_sender import get_sender

    from_email = (
        form_obj.user.from_email
        or getattr(form_obj.user, "smtp_user", None)
        or form_obj.user.email
        or ""
    )
    if not from_email:
        logger.warning(
            "No from_email configured for user %s, skipping verification email",
            form_obj.user.id,
        )
        return

    sender = get_sender(form_obj.user)
    safe_first_name = escape(first_name)
    greeting = f"Hola {safe_first_name}," if safe_first_name else "Hola,"
    html = _verification_email_html(form_obj, greeting, verify_url)

    try:
        sender.send(
            to_email=email,
            to_name=first_name,
            from_name=form_obj.user.from_name or "Newsletter",
            from_email=from_email,
            subject="Último paso: confirma tu correo para recibir tu roadmap de ciberseguridad",
            html=html,
            campaign_id=None,
            subscriber_id=None,
        )
    except Exception:
        logger.exception("Error sending verification email to %s for form %s", email, form_obj.id)


# ---------------------------------------------------------------------------
# Authenticated ViewSet (CRUD + embed)
# ---------------------------------------------------------------------------

class SubscriptionFormViewSet(viewsets.ModelViewSet):
    serializer_class = SubscriptionFormSerializer

    def get_queryset(self):
        from apps.accounts.serializers import get_admin_user
        return SubscriptionForm.objects.filter(user=get_admin_user() or self.request.user)

    def perform_create(self, serializer):
        from apps.accounts.serializers import get_admin_user
        serializer.save(user=get_admin_user() or self.request.user)

    @action(detail=True, methods=["get"])
    def embed(self, request, pk=None):
        """Returns the HTML snippet to embed in external websites."""
        form = self.get_object()
        base = settings.PUBLIC_BASE_URL.rstrip("/")
        html = _build_embed_html(form, base)
        return Response({"html": html, "url": f"{base}/subscribe/{form.id}/"})


# ---------------------------------------------------------------------------
# Public views (no authentication required)
# ---------------------------------------------------------------------------

class SubscribeTokenView(APIView):
    """Entrega el token anti-bot a los formularios de la web (CORS acotado)."""
    permission_classes = [AllowAny]
    throttle_scope = "subscribe"

    def get(self, request):
        resp = JsonResponse({"tk": make_antibot_token()})
        origin = request.META.get("HTTP_ORIGIN", "")
        if origin in _SUBSCRIBE_ORIGINS:
            resp["Access-Control-Allow-Origin"] = origin
            resp["Vary"] = "Origin"
        resp["Cache-Control"] = "no-store"
        return resp


class SubscribeView(APIView):
    permission_classes = [AllowAny]
    throttle_scope = "subscribe"

    def post(self, request, form_id):
        # Honeypot: if the hidden website field is filled, silently ignore
        if request.data.get("website") or request.POST.get("website"):
            return HttpResponse(FORM_PAGE.format(
                title="Revisa tu correo para recibir el recurso",
                body='<div class="ico">&#x1F4E9;</div><h1>¡Ya casi está!</h1><p>Confirma tu correo desde el email que te hemos enviado y recibirás el recurso en tu bandeja en unos minutos.</p>'
            ))

        form_obj = get_object_or_404(SubscriptionForm, pk=form_id, is_active=True)

        if not antibot_ok(request.POST.get("tk") or request.data.get("tk")):
            logger.info("Alta rechazada por anti-bot (sin token valido) form=%s", form_id)
            return HttpResponse(FORM_PAGE.format(
                title="No hemos podido verificarte",
                body='<div class="ico">&#x1F6E1;&#xFE0F;</div><h1>No hemos podido verificarte</h1><p>Vuelve a la p&aacute;gina, espera un par de segundos y pulsa de nuevo &laquo;Suscribirme&raquo;. Necesitas tener JavaScript activado.</p>'
            ), status=400)

        # Support both JSON and form data
        if request.content_type and "application/json" in request.content_type:
            data = request.data
        else:
            data = request.POST

        email = (data.get("email") or "").strip().lower()
        first_name = (data.get("first_name") or "").strip()[:100]
        last_name = (data.get("last_name") or "").strip()[:100]

        if not email or "@" not in email:
            return HttpResponse(FORM_PAGE.format(
                title="Email inválido",
                body='<div class="ico">&#x26A0;&#xFE0F;</div><h1>Email inválido</h1><p>Por favor, introduce una dirección de correo válida.</p>'
            ), status=400)

        # Lista de supresión (emails borrados por el operador, p. ej. solicitud
        # de supresión RGPD): respuesta IDÉNTICA a la normal pero sin enviar
        # correo ni registrar intento — el formulario no puede usarse para
        # bombardear con opt-ins a una dirección suprimida ni para sondear su
        # estado (el submitter no distingue esta página de la normal).
        from apps.subscribers.models import DeletedSubscriber
        if DeletedSubscriber.objects.filter(email=email).exists():
            return HttpResponse(FORM_PAGE.format(
                title="Revisa tu correo para recibir el recurso",
                body='<div class="ico">&#x1F4E9;</div><h1>¡Ya casi está!</h1><p>Confirma tu correo desde el email que te hemos enviado y recibirás el recurso en tu bandeja en unos minutos.</p>'
            ))

        # Check if already an active subscriber
        from apps.subscribers.views import _get_or_create_default_list
        from apps.subscribers.models import Subscriber

        lst = form_obj.target_list or _get_or_create_default_list(form_obj.user)
        existing = Subscriber.objects.filter(list=lst, email=email, status="active").first()

        # Trazabilidad: cada envío del formulario queda registrado con su origen (aunque nunca confirme).
        attempt = None
        try:
            from apps.analytics.attribution import clean_attribution
            from apps.analytics.models import SignupAttempt
            _attr = clean_attribution(data, request.META.get("HTTP_REFERER", ""))
            attempt = SignupAttempt.objects.create(
                form=form_obj, email=email[:254],
                outcome="already_subscribed" if existing else "pending",
                subscriber=existing, **_attr,
            )
        except Exception:
            logger.exception("No se pudo registrar el intento de alta de %s", email)

        if existing:
            # Quien vuelve a pedir el recurso no debe encontrarse un callejón sin salida:
            # se le muestran directamente los enlaces (son públicos).
            extra = ""
            _auto = getattr(form_obj, "automation", None)
            _res = _FORM_RESOURCES.get(getattr(_auto, "name", None))
            if _res:
                items = "".join(f'<li style="margin:8px 0"><a href="{u}">{escape(t)}</a></li>' for t, u in _res)
                extra = f'<p>Por si no lo encuentras en tu correo, aquí tienes el recurso:</p><ul style="text-align:left;list-style:none;padding:0">{items}</ul>'
            return HttpResponse(FORM_PAGE.format(
                title="Ya suscrito",
                body=f'<div class="ico">&#x2705;</div><h1>Ya estás suscrito</h1><p>El correo <span class="email">{escape(email)}</span> ya forma parte de esta newsletter.</p>{extra}'
            ))

        # Generate token and send verification email
        token = make_subscription_token(email, form_obj.id, first_name, last_name, attempt.id if attempt else "")
        base = settings.PUBLIC_BASE_URL.rstrip("/")
        verify_url = f"{base}/verify-subscription/{token}/"

        _send_verification_email(form_obj, email, first_name, verify_url)

        # Escapa los datos del formulario (entrada pública reflejada en HTML).
        safe_email = escape(email)
        safe_name = escape(first_name)
        greeting = f"¡Ya casi está, {safe_name}!" if safe_name else "¡Ya casi está!"
        body = (
            '<div class="ico">&#x1F4E9;</div>'
            f'<h1>{greeting}</h1>'
            f'<p>Te acabamos de enviar un email a <span class="email">{safe_email}</span>. '
            'Ábrelo y pulsa el botón de confirmación.</p>'
            '<p class="muted">¿No lo ves? Revisa la carpeta de spam o promociones. El enlace caduca en 48 horas.</p>'
        )
        return HttpResponse(FORM_PAGE.format(title="Revisa tu correo para recibir el recurso", body=body))


class VerifySubscriptionView(APIView):
    permission_classes = [AllowAny]

    @staticmethod
    def _opt_out_at(subscriber):
        """Fecha del opt-out vigente (baja o último rebote duro), o None."""
        if subscriber.status == "unsubscribed":
            return subscriber.unsubscribed_at
        if subscriber.status == "bounced":
            from apps.analytics.models import EmailBounce
            latest_bounce = (
                EmailBounce.objects
                .filter(subscriber=subscriber, bounce_type="hard")
                .order_by("-bounced_at")
                .first()
            )
            return latest_bounce.bounced_at if latest_bounce else None
        return None

    @staticmethod
    def _stale_link_response(subscriber):
        """Página para un enlace emitido ANTES del opt-out: no reactiva (CWE-840)."""
        if subscriber.status == "unsubscribed":
            title = "Ya estás dado de baja"
            body = '<div class="ico">&#x2705;</div><h1>Ya estás dado de baja</h1><p>Este enlace de confirmación se emitió antes de tu baja, por eso no hemos reactivado tu suscripción. Si quieres volver a suscribirte, rellena de nuevo el formulario de alta.</p>'
        elif subscriber.status == "bounced":
            title = "Dirección desactivada"
            body = '<div class="ico">&#x2705;</div><h1>Dirección desactivada</h1><p>Este enlace de confirmación se emitió antes del último rebote de esta dirección, por eso no la hemos reactivado. Si quieres volver a suscribirte, rellena de nuevo el formulario de alta.</p>'
        else:
            title = "Suscripción no reactivada"
            body = '<div class="ico">&#x2705;</div><h1>Suscripción no reactivada</h1><p>Este enlace de confirmación es demasiado antiguo para reactivar esta dirección. Rellena de nuevo el formulario de alta si quieres suscribirte.</p>'
        return HttpResponse(FORM_PAGE.format(title=title, body=body))

    def _confirmation_inputs(self, token):
        """Parsea el token y resuelve el formulario: (data, form_obj, error)."""
        try:
            data = parse_subscription_token(token)
        except signing.SignatureExpired:
            body = '<div class="ico">&#x23F0;</div><h1>Enlace caducado</h1><p>El enlace de confirmación ha caducado (48 h). Vuelve a rellenar el formulario para recibir uno nuevo.</p>'
            return None, None, HttpResponse(FORM_PAGE.format(title="Enlace caducado", body=body), status=400)
        except signing.BadSignature:
            body = '<div class="ico">&#x26A0;&#xFE0F;</div><h1>Enlace inválido</h1><p>Este enlace no es válido.</p>'
            return None, None, HttpResponse(FORM_PAGE.format(title="Enlace inválido", body=body), status=400)

        try:
            form_obj = SubscriptionForm.objects.get(pk=data["f"])
        except SubscriptionForm.DoesNotExist:
            body = '<div class="ico">&#x26A0;&#xFE0F;</div><h1>Formulario no encontrado</h1>'
            return None, None, HttpResponse(FORM_PAGE.format(title="Error", body=body), status=404)
        return data, form_obj, None

    @staticmethod
    def _reactivation_page(email):
        """Página intermedia para reactivar una baja/rebote: exige acción humana.

        La baja se deshace solo con el POST explícito del titular (pulsar el
        botón). El GET del enlace —que clientes de correo y gateways de
        seguridad corporativos (detonación de URLs) lanzan sin ninguna acción
        humana— renderiza esta página SIN tocar la base de datos: el re-alta
        sigue siendo posible, pero nadie reactiva un opt-out con un fetch
        automático (CWE-840). No lleva CSRF: la capacidad está en el token
        firmado de la propia URL, que solo llega al titular.
        """
        safe_email = escape(email)
        body = (
            '<div class="ico">&#x1F4E9;</div>'
            '<h1>Confirma tu suscripción</h1>'
            f'<p>Vas a reactivar la suscripción de <span class="email">{safe_email}</span>.</p>'
            '<form method="post" action="">'
            '<button type="submit" style="background:#2563eb;color:#fff;border:0;border-radius:8px;'
            'padding:12px 22px;font-size:15px;cursor:pointer;margin-top:0.75rem">Reactivar mi suscripción</button>'
            '</form>'
            '<p class="muted">Si no esperabas este correo, no hagas nada: tu baja se mantiene.</p>'
        )
        return HttpResponse(FORM_PAGE.format(title="Confirma tu suscripción", body=body))

    def get(self, request, token):
        data, form_obj, error = self._confirmation_inputs(token)
        if error:
            return error

        from apps.subscribers.views import _get_or_create_default_list
        from apps.subscribers.models import Subscriber

        # Lista de supresión (DeletedSubscriber): si el operador borró esta
        # dirección —p. ej. solicitud de supresión RGPD— sus tokens emitidos
        # antes del borrado mueren con él. Sin este check, un enlace viejo
        # (<48 h) reabierto recreaba la fila como active vía get_or_create
        # (created=True se saltaba el guard iat de 9713ede, CWE-863).
        from apps.subscribers.models import DeletedSubscriber
        if DeletedSubscriber.objects.filter(email=data["e"]).exists():
            body = '<div class="ico">&#x26A0;&#xFE0F;</div><h1>Este enlace ya no es válido</h1><p>La suscripción asociada a este enlace fue eliminada y no puede recuperarse desde aquí.</p>'
            return HttpResponse(FORM_PAGE.format(title="Enlace no válido", body=body))

        email = data["e"]
        first_name = data.get("fn", "")
        last_name = data.get("ln", "")

        lst = form_obj.target_list or _get_or_create_default_list(form_obj.user)
        subscriber, created = Subscriber.objects.get_or_create(
            list=lst,
            email=email,
            defaults={"first_name": first_name, "last_name": last_name, "status": "active"},
        )
        reactivated = False
        if not created and subscriber.status != "active":
            # Un enlace de confirmación solo reactiva si se emitió DESPUÉS del
            # opt-out (formulario nuevo del interesado). Un token anterior a la
            # baja/rebote es un enlace viejo en la bandeja —reapertura,
            # prefetcher o escáner— y no debe deshacer la baja (CWE-840).
            # Sin iat (tokens anteriores a este campo) se trata como antiguo.
            opt_out_at = self._opt_out_at(subscriber)
            try:
                issued_at = float(data.get("iat") or 0)
            except (TypeError, ValueError):
                issued_at = 0.0
            if opt_out_at is None or issued_at <= opt_out_at.timestamp():
                return self._stale_link_response(subscriber)
            # La baja/rebote NO se deshace en un GET: clientes de correo y
            # gateways de seguridad fetchan enlaces sin acción humana, y aquí
            # el flip silencioso reactivaba el opt-out y borraba su marca de
            # tiempo. El GET solo muestra la página intermedia; la
            # reactivación exige el POST explícito del titular (ver post()).
            return self._reactivation_page(subscriber.email)

        # Alta nueva (o suscriptor ya activo que re-confirma): sin cambio de
        # estado sensible, el GET directo confirma como siempre.
        return self._finalize_confirmation(subscriber, form_obj, data, reactivated=False)

    def post(self, request, token):
        """Reactivación explícita del titular: la única vía que deshace una
        baja/rebote. Reaplica el mismo control iat que el GET para que un
        enlace anterior al opt-out no reactive tampoco por esta vía."""
        data, form_obj, error = self._confirmation_inputs(token)
        if error:
            return error

        from apps.subscribers.views import _get_or_create_default_list
        from apps.subscribers.models import Subscriber

        # Mismo check de supresión que el GET (ver comentario allí): el POST
        # tampoco puede recrear una dirección borrada por el operador.
        from apps.subscribers.models import DeletedSubscriber
        if DeletedSubscriber.objects.filter(email=data["e"]).exists():
            body = '<div class="ico">&#x26A0;&#xFE0F;</div><h1>Este enlace ya no es válido</h1><p>La suscripción asociada a este enlace fue eliminada y no puede recuperarse desde aquí.</p>'
            return HttpResponse(FORM_PAGE.format(title="Enlace no válido", body=body))

        lst = form_obj.target_list or _get_or_create_default_list(form_obj.user)
        subscriber, created = Subscriber.objects.get_or_create(
            list=lst,
            email=data["e"],
            defaults={"first_name": data.get("fn", ""), "last_name": data.get("ln", ""), "status": "active"},
        )
        reactivated = False
        if not created and subscriber.status != "active":
            opt_out_at = self._opt_out_at(subscriber)
            try:
                issued_at = float(data.get("iat") or 0)
            except (TypeError, ValueError):
                issued_at = 0.0
            if opt_out_at is None or issued_at <= opt_out_at.timestamp():
                return self._stale_link_response(subscriber)
            reactivated = True
            subscriber.status = "active"
            update_fields = ["status"]
            if subscriber.unsubscribed_at:
                subscriber.unsubscribed_at = None
                update_fields.append("unsubscribed_at")
            subscriber.save(update_fields=update_fields)

        return self._finalize_confirmation(subscriber, form_obj, data, reactivated=reactivated)

    def _finalize_confirmation(self, subscriber, form_obj, data, reactivated):
        """Cola común tras confirmar (GET de alta nueva o POST de reactivación):
        trazabilidad de origen, disparo de automatizaciones y página final."""
        # Trazabilidad: fija el origen (first-touch) y cierra el intento de alta.
        try:
            from django.utils import timezone as _tz
            from apps.analytics.models import SignupAttempt
            attempt = SignupAttempt.objects.filter(pk=data.get("a")).first() if data.get("a") else None
            if attempt:
                if not subscriber.source:
                    for f in ("source", "utm_source", "utm_medium", "utm_campaign", "utm_content", "landing_path",
                              "referrer_host", "manychat_sid", "manychat_pid", "visitor_id"):
                        setattr(subscriber, f, getattr(attempt, f))
                    subscriber.attribution_method = "captured"
                    subscriber.save(update_fields=["source", "utm_source", "utm_medium", "utm_campaign", "utm_content",
                                                   "landing_path", "referrer_host", "manychat_sid", "manychat_pid",
                                                   "visitor_id", "attribution_method"])
                attempt.outcome, attempt.confirmed_at, attempt.subscriber = "confirmed", _tz.now(), subscriber
                attempt.save(update_fields=["outcome", "confirmed_at", "subscriber"])
            elif not subscriber.source:
                # Alta sin datos de origen (enlace de confirmación anterior a la trazabilidad).
                subscriber.source, subscriber.attribution_method = "web", "inferred"
                subscriber.save(update_fields=["source", "attribution_method"])
        except Exception:
            logger.exception("No se pudo guardar el origen del suscriptor %s", subscriber.email)

        # Trigger automations if available (dynamic import to avoid circular imports)
        try:
            from apps.automations.tasks import trigger_automation_for_subscriber
            trigger_automation_for_subscriber.delay(str(subscriber.id), str(form_obj.id), bool(reactivated))
        except Exception:
            pass  # automations app may not be available yet

        # Escapar valores controlados por el usuario antes de interpolarlos en HTML
        # (success_message es editable por cualquier usuario autenticado → stored XSS).
        success_msg = escape(form_obj.success_message)
        safe_email = escape(subscriber.email)
        body = f'<div class="ico">&#x1F389;</div><h1>¡Suscripción confirmada!</h1><p>{success_msg}</p><p><span class="email">{safe_email}</span></p>'

        if form_obj.redirect_url:
            # Solo redirigir a http/https. Bloquea esquemas peligrosos
            # (javascript:, data:) y URLs scheme-relative (//evil.com) para que
            # el endpoint público no se use como redirector de phishing.
            from urllib.parse import urlparse
            if urlparse(form_obj.redirect_url).scheme in ("http", "https"):
                return HttpResponseRedirect(form_obj.redirect_url)

        return HttpResponse(FORM_PAGE.format(title="Suscrito!", body=body))
