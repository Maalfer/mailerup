import logging
import os
import re
import ssl
from abc import ABC, abstractmethod
from html.parser import HTMLParser

logger = logging.getLogger(__name__)


class BaseEmailSender(ABC):
    @abstractmethod
    def send(self, to_email, to_name, from_name, from_email, subject, html,
             campaign_id=None, subscriber_id=None, list_unsubscribe_url=None) -> str:
        """Envía el correo y devuelve el Message-ID RFC usado para poder
        correlacionar un posterior DSN con este envío concreto."""
        pass


_BLOCK_TAGS = frozenset(("p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "li", "tr",
                         "pre", "table", "blockquote"))
_IGNORED_TAGS = frozenset(("script", "style", "head", "title", "noscript", "template"))


class _HTMLToText(HTMLParser):
    """Extracción de texto plano en tiempo LINEAL (html.parser con estados).

    Sustituye a la versión regex: `<(script|style|head)…>.*?</\\1>` con N
    aperturas sin cerrar era O(N²) dentro del motor `re`; con el GIL tomado y
    el despliegue documentado de 1 worker, un cuerpo de campaña con 60.000
    `<style>` sin cerrar congelaba la instancia entera minutos por envío
    (ReDoS, CWE-1333/CWE-400). Mantiene el formato de salida anterior:
    script/style/head fuera, preheader `display:none` fuera, enlaces como
    «texto (url)» (sin # ni mailto:), <br> y cierres de bloque a saltos.
    """

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.chunks = []
        self.ignore_depth = 0   # dentro de script/style/head/title/...
        self.div_drops = []     # pila: True = <div> preheader oculto (display:none)
        self.link_depth = 0
        self.link_href = None
        self.link_text = []

    def _suppressed(self):
        return self.ignore_depth > 0 or any(self.div_drops)

    def _flush_link(self):
        href = self.link_href or ""
        text = "".join(self.link_text).strip()
        if text and href and not href.startswith(("#", "mailto:")):
            self.chunks.append(f"{text} ({href})")
        elif text:
            self.chunks.append(text)
        self.link_depth = 0
        self.link_href = None
        self.link_text = []

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in _IGNORED_TAGS:
            self.ignore_depth += 1
            return
        if tag == "div":
            # El <div> preheader oculto se suprime con su contenido; el
            # bookkeeping de la pila va SIEMPRE (suprimido o no).
            style = ""
            for k, v in attrs:
                if k == "style" and v:
                    style = v.lower().replace(" ", "")
                    break
            self.div_drops.append("display:none" in style)
            return
        if tag == "a":
            if self.link_depth == 0:
                self.link_depth = 1
                self.link_href = dict(attrs).get("href") or ""
                self.link_text = []
            else:  # <a> anidado: solo contabilidad, el flush es del primero
                self.link_depth += 1
            return
        if tag in ("br", "hr"):
            if not self._suppressed():
                self.chunks.append("\n")
            return
        # El resto de aperturas no añaden nada: los saltos van en los cierres
        # de bloque (igual que en la versión regex).

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in _IGNORED_TAGS:
            self.ignore_depth = max(0, self.ignore_depth - 1)
            return
        if tag == "div":
            if self.div_drops:
                self.div_drops.pop()
            return
        if tag == "a":
            if self.link_depth:
                self.link_depth -= 1
                if self.link_depth == 0:
                    self._flush_link()
            return
        if tag in _BLOCK_TAGS and not self._suppressed():
            self.chunks.append("\n\n")

    def handle_data(self, data):
        if self._suppressed():
            return
        if self.link_depth:
            self.link_text.append(data)
        else:
            self.chunks.append(data)


def html_to_text(html: str) -> str:
    """Versión text/plain legible del HTML (enlaces como «texto (url)»).

    Un multipart/alternative con un texto real (en vez de «tu cliente no soporta
    HTML») mejora la entregabilidad: los filtros de spam penalizan los correos
    cuya parte de texto está vacía o es un relleno.

    Implementado con html.parser en tiempo lineal sobre el tamaño del cuerpo:
    el HTML lo controla un usuario cualquiera (cuerpo de campaña compartida) y
    corre en el único proceso que sirve la instancia.
    """
    if not html:
        return ""
    parser = _HTMLToText()
    try:
        parser.feed(html)
        parser.close()
        if parser.link_depth:  # <a> sin cerrar al final del cuerpo
            parser._flush_link()
    except Exception:
        # HTML roto jamás debe romper un envío: devolvemos lo acumulado.
        pass
    t = "".join(parser.chunks)
    t = re.sub(r"[ \t]+\n", "\n", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip() + "\n"


class EmailSendError(Exception):
    pass


class SMTPSender(BaseEmailSender):
    def __init__(self, host, port, user, password, use_tls=True, use_ssl=False, ca_file=None):
        self.host = host
        self.port = port
        self.user = user
        self.password = password
        self.use_tls = use_tls
        self.use_ssl = use_ssl
        # CA propia para relays autoalojados con certificado autofirmado. Si es
        # None, se lee SMTP_CA_FILE del .env en cada envío (mismo patrón que
        # BOUNCE_EMAIL más abajo) para que el cambio no requiera reinicio.
        self.ca_file = ca_file

    def _ssl_context(self) -> "ssl.SSLContext":
        """Contexto SSL que VERIFICA el certificado del relay (CWE-295).

        Sin contexto, smtplib usa ssl._create_stdlib_context(), que no comprueba
        ni la cadena ni el nombre del host: cualquier MITM en la ruta hacia el
        relay (o que falsifique su DNS) completaba el handshake con un
        certificado autofirmado de cualquier nombre y recibía después AUTH PLAIN
        con la contraseña de envío y el mensaje completo. SMTP_CA_FILE apunta a
        una CA propia para relays con certificado autofirmado legítimo — nunca
        desactivar la verificación como alternativa.
        """
        ca_file = (self.ca_file or "").strip()
        if not ca_file:
            from apps.accounts.env_file import read_env_file
            ca_file = (read_env_file().get("SMTP_CA_FILE") or "").strip()
        if ca_file:
            if not os.path.exists(ca_file):
                raise EmailSendError(f"SMTP_CA_FILE no existe o no es legible: {ca_file}")
            return ssl.create_default_context(cafile=ca_file)
        return ssl.create_default_context()

    @staticmethod
    def _cert_error_message(host) -> str:
        return (
            f"El certificado TLS de {host} no es de confianza (cadena o nombre "
            f"del host no válidos). Comprueba que el host configurado es el del "
            f"relay; si tu relay usa una CA propia, apunta SMTP_CA_FILE a su "
            f"certificado de CA en backend/.env."
        )

    def send(self, to_email, to_name, from_name, from_email, subject, html,
             campaign_id=None, subscriber_id=None, list_unsubscribe_url=None):
        import secrets
        import smtplib
        import socket
        import time
        from email.message import EmailMessage
        from email.utils import formataddr, formatdate

        if not self.host:
            raise EmailSendError("Falta el host SMTP en ajustes.")
        if not from_email and not self.user:
            raise EmailSendError("Falta el email del remitente.")

        # El servidor SMTP solo permite enviar como el usuario autenticado.
        # Si el From no coincide, Raiola/IONOS aceptan pero el receptor descarta por SPF.
        # Forzamos el From visible al smtp_user cuando hay desalineación de dominio.
        final_from = from_email or self.user
        if self.user and "@" in self.user and "@" in final_from:
            if final_from.split("@", 1)[1].lower() != self.user.split("@", 1)[1].lower():
                final_from = self.user

        msg = EmailMessage()
        msg["From"] = formataddr((from_name or "", final_from))
        msg["To"] = formataddr((to_name or "", to_email))
        msg["Subject"] = subject
        # Message-ID propio con el dominio del remitente. IMPRESCINDIBLE para DKIM
        # con Raiola: si el mensaje sale sin Message-ID, com1033 lo firma (lo
        # incluye en h=) pero el relay de salida (admin.relay.raiolanetworks.com)
        # le añade/reescribe uno DESPUÉS de firmar, rompiendo la firma. Fijándolo
        # aquí, com1033 firma este Message-ID y el relay ya no lo toca → DKIM pass.
        # La parte aleatoria se genera con CSPRNG (secrets.randbits), NO con
        # make_msgid(): make_msgid usa random.getrandbits(64) —MT19937, no
        # criptográfico— y el boundary MIME que genera email.generator usa
        # random.randrange del MISMO estado global. Con el despliegue
        # documentado de 1 worker (web + scheduler comparten estado), 127/128
        # bits por email son observables desde los correos recibidos y ~400
        # correos bastan para recuperar el estado por álgebra GF(2) y predecir
        # el Message-ID del siguiente envío. El Message-ID es la credencial de
        # correlación de los NDR (bounce_processing solo acepta un DSN cuyo
        # Message-ID case con un envío real: asumía que era impredecible), así
        # que predecible = falsificación de rebotes (CWE-338). Se conserva el
        # formato <timeval.pid.rand@dominio> para que el relay no lo reescriba.
        msg["Message-ID"] = (
            f"<{int(time.time() * 100)}.{os.getpid()}.{secrets.randbits(64)}"
            f"@{final_from.rsplit('@', 1)[-1]}>"
        )
        msg["Date"] = formatdate(localtime=True)
        # Cabeceras de baja en un clic (RFC 8058). Gmail/Yahoo las exigen a
        # remitentes masivos: muestran el botón "Cancelar suscripción" y, al
        # pulsarlo, hacen POST a la URL (sin abrir el correo). Reduce marcas de
        # spam y mejora la reputación de envío.
        if list_unsubscribe_url:
            msg["List-Unsubscribe"] = f"<{list_unsubscribe_url}>"
            msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
        # Feedback-ID (Google Postmaster): permite el bucle de retroalimentación
        # de spam por campaña. Formato campaña:tipo:origen:remitente; el último
        # campo (ID del remitente) debe ser constante para todo el tráfico.
        _fb_dom = final_from.rsplit("@", 1)[-1]
        msg["Feedback-ID"] = f"{campaign_id or 'automation'}:newsletter:mailerup:{_fb_dom}"
        msg.set_content(html_to_text(html) or "Abre este correo en un cliente con soporte HTML.")
        msg.add_alternative(html, subtype="html")
        # Boundary MIME también con CSPRNG: el generator estándar (_make_boundary)
        # usa random.randrange del mismo estado MT19937 y filtraba otros 63 bits
        # observables por email, que es lo que hacía viable la recuperación del
        # estado junto al Message-ID (127/128 bits por correo). Fijarlo antes de
        # serializar hace que el generator no invoque _make_boundary.
        msg.set_boundary(f"=============== {secrets.randbits(63):015d} ==")

        # Contexto verificador ANTES de conectar: SMTP_SSL negocia el TLS
        # implícito en el constructor y starttls() re-eleva la conexión, ambos
        # con la misma política de verificación.
        ctx = self._ssl_context()

        try:
            if self.use_ssl:
                conn = smtplib.SMTP_SSL(self.host, self.port, timeout=20, context=ctx)
            else:
                conn = smtplib.SMTP(self.host, self.port, timeout=20)
        except ssl.SSLCertVerificationError:
            raise EmailSendError(self._cert_error_message(self.host))
        except (socket.gaierror, socket.timeout, ConnectionRefusedError, OSError) as exc:
            raise EmailSendError(
                f"No se pudo conectar a {self.host}:{self.port} ({exc.__class__.__name__}: {exc})"
            )

        try:
            conn.ehlo()
            if not self.use_ssl and self.use_tls:
                try:
                    conn.starttls(context=ctx)
                    conn.ehlo()
                except ssl.SSLCertVerificationError:
                    raise EmailSendError(self._cert_error_message(self.host))
                except (smtplib.SMTPException, ssl.SSLError) as exc:
                    raise EmailSendError(f"STARTTLS falló: {exc}")
            if self.user:
                try:
                    conn.login(self.user, self.password)
                except smtplib.SMTPAuthenticationError as exc:
                    raise EmailSendError(
                        f"Autenticación SMTP rechazada por {self.host} "
                        f"(código {exc.smtp_code}): {exc.smtp_error.decode(errors='ignore') if isinstance(exc.smtp_error, bytes) else exc.smtp_error}"
                    )
                except smtplib.SMTPException as exc:
                    raise EmailSendError(f"Error de login SMTP: {exc}")
            try:
                # from_addr/to_addrs explícitos = controlamos el envelope MAIL FROM
                # y RCPT TO, en vez de dejar que smtplib los infiera del header.
                # Usamos la dirección de rebotes como envelope MAIL FROM para que los NDR
                # externos (Gmail lleno, dominio inexistente, etc.) no lleguen a mario@.
                from apps.accounts.env_file import read_env_file as _re
                _env = _re()
                _bounce_addr = (_env.get('BOUNCE_EMAIL') or '').strip() or self.user or final_from
                refused = conn.send_message(msg, from_addr=_bounce_addr, to_addrs=[to_email])
            except smtplib.SMTPRecipientsRefused as exc:
                raise EmailSendError(f"Destinatarios rechazados: {exc.recipients}")
            except smtplib.SMTPSenderRefused as exc:
                raise EmailSendError(
                    f"Remitente rechazado ({exc.smtp_code}): {exc.smtp_error}"
                )
            except smtplib.SMTPDataError as exc:
                raise EmailSendError(
                    f"Servidor rechazó el mensaje ({exc.smtp_code}): {exc.smtp_error}"
                )
            except smtplib.SMTPException as exc:
                raise EmailSendError(f"Error SMTP enviando: {exc}")
            if refused:
                raise EmailSendError(f"Destinatarios rechazados: {refused}")
        finally:
            try:
                conn.quit()
            except Exception:
                try:
                    conn.close()
                except Exception:
                    pass  # Best-effort cleanup — connection already gone

        # Devolvemos el Message-ID RFC real, no un id interno: el procesador
        # de rebotes lo necesita para correlacionar el DSN entrante con ESTE
        # envío concreto. Sin esa correlación, un NDR forjado con cualquier
        # Final-Recipient podría silenciar a un suscriptor con historial.
        return str(msg["Message-ID"])


class NullSender(BaseEmailSender):
    """No envía nada, solo registra el ID. Para modo local sin proveedor."""
    def send(self, to_email, to_name, from_name, from_email, subject, html,
             campaign_id=None, subscriber_id=None, list_unsubscribe_url=None):
        # Modo local: no hay envío real ni DSN que correlacionar.
        return f"local-{campaign_id or ''}-{subscriber_id or ''}"


def smtp_config_from_env():
    """SMTP connection config read fresh from the .env file, or None if unset.

    SMTP credentials are stored in .env (not the DB) when saved from the UI, so
    we read them here. Reading the file fresh means changes apply without a
    restart and are seen by every worker process.
    """
    from apps.accounts.env_file import read_env_file

    env = read_env_file()
    host = (env.get("SMTP_HOST") or "").strip()
    if not host:
        return None
    try:
        port = int(env.get("SMTP_PORT") or 587)
    except (TypeError, ValueError):
        port = 587
    return {
        "host": host,
        "port": port,
        "user": env.get("SMTP_USER", ""),
        "password": env.get("SMTP_PASSWORD", ""),
        "use_tls": env.get("SMTP_USE_TLS", "True") == "True",
        "use_ssl": env.get("SMTP_USE_SSL", "False") == "True",
    }


def _build_sender(u) -> "BaseEmailSender | None":
    prov = u.email_provider
    if prov != "local":
        # Prefer SMTP credentials stored in .env; fall back to legacy DB fields
        # (installs that configured SMTP before credentials moved to .env).
        cfg = smtp_config_from_env()
        if cfg:
            # During the transition the password may still live in the DB while
            # the rest has moved to .env — fall back so sending keeps working.
            if not cfg["password"] and u.smtp_password:
                cfg["password"] = u.smtp_password
            return SMTPSender(**cfg)
        if u.smtp_host:
            return SMTPSender(
                host=u.smtp_host,
                port=u.smtp_port or 587,
                user=u.smtp_user,
                password=u.smtp_password,
                use_tls=u.smtp_use_tls,
                use_ssl=u.smtp_use_ssl,
            )
    return None


def get_sender(user) -> BaseEmailSender:
    sender = _build_sender(user)
    if sender:
        return sender
    # Non-admins inherit the shared provider config from the first admin.
    if not user.is_staff:
        from apps.accounts.serializers import get_admin_user
        admin = get_admin_user()
        if admin and admin.id != user.id:
            sender = _build_sender(admin)
            if sender:
                return sender
    return NullSender()
