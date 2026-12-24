"""Ingesta de rebotes (NDR) desde el buzón local de bounces.

`bounces@` tiene su propio Maildir en el mismo servidor (ver
/etc/postfix/vmailbox), así que leemos los ficheros directamente del disco en
vez de montar un cliente IMAP. Cada NDR es un DSN estándar (RFC 3464):
multipart/report con una parte message/delivery-status que trae
Final-Recipient/Action/Status por destinatario.

Un DSN es contenido entrante NO autenticado: `Final-Recipient` por sí solo no
prueba nada (cualquiera puede redactar un NDR falso). Por eso solo se honra un
rebote si el DSN incluye el Message-ID del mensaje original y ese Message-ID
corresponde a un CampaignSend/AutomationSend real para la misma dirección. El
Message-ID se persiste al enviar (SMTPSender.send lo devuelve). Sin esa
correlación el NDR se descarta — fail closed — aunque la dirección tenga
envíos previos.

Un rebote dominio 5.x.x (hard) marca al suscriptor como 'bounced' para dejar
de enviarle; 4.x.x (soft) solo se registra.
"""
import email
import logging
import os
from email.policy import default as _default_policy

from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from apps.integrations import throttle

logger = logging.getLogger(__name__)


def _iter_maildir_files(maildir_path):
    for sub in ("new", "cur"):
        d = os.path.join(maildir_path, sub)
        if not os.path.isdir(d):
            continue
        for name in os.listdir(d):
            path = os.path.join(d, name)
            if os.path.isfile(path):
                yield path


def _clean_message_id(value):
    """Normaliza un Message-ID para compararlo: sin <>, sin espacios, en
    minúsculas (el dominio es case-insensitive y nuestro local-part es hex)."""
    if value is None:
        return ""
    text = str(value).strip()
    if text.startswith("<") and text.endswith(">"):
        text = text[1:-1].strip()
    return text.lower()


def _message_id_from_headers(message):
    if message is None:
        return ""
    for name in ("Message-ID", "Message-Id"):
        mid = _clean_message_id(message.get(name))
        if mid:
            return mid
    return ""


def _extract_original_message_id(msg):
    """Extrae el Message-ID del mensaje original devuelto en el DSN.

    Los MTA lo devuelven de varias formas: en la parte `message/rfc822`, en
    `text/rfc822-headers`, o (algunos) como campo `Original-Message-ID` del
    propio delivery-status. Se comprueban todas; si no aparece, no hay prueba
    de correlación y el NDR debe descartarse."""
    # Algunos relays lo copian como cabecera superior del DSN.
    for name in ("Original-Message-ID", "Original-Message-Id"):
        mid = _clean_message_id(msg.get(name))
        if mid:
            return mid

    for part in msg.walk():
        ctype = part.get_content_type()

        if ctype == "message/delivery-status":
            payload = part.get_payload()
            blocks = payload if isinstance(payload, list) else [part]
            for block in blocks:
                for name in ("Original-Message-ID", "Original-Message-Id"):
                    mid = _clean_message_id(block.get(name))
                    if mid:
                        return mid

        elif ctype in ("message/rfc822", "message/global"):
            # Con policy=default el payload de message/rfc822 es una lista
            # cuyo primer elemento son las cabeceras del mensaje original.
            # get_payload(decode=True) daría el cuerpo, no las cabeceras.
            mid = _message_id_from_headers(part)
            if mid:
                return mid
            payload = part.get_payload()
            if isinstance(payload, list):
                for embedded in payload:
                    mid = _message_id_from_headers(embedded)
                    if mid:
                        return mid
            else:
                mid = _message_id_from_headers(payload)
                if mid:
                    return mid

        elif ctype in ("text/rfc822-headers", "message/global-headers", "text/global-headers"):
            payload = part.get_payload()
            if isinstance(payload, list):
                payload = "".join(str(p) for p in payload)
            if isinstance(payload, bytes):
                payload = payload.decode("utf-8", errors="replace")
            if isinstance(payload, str):
                try:
                    embedded = email.message_from_string(payload, policy=_default_policy)
                except Exception:
                    logger.debug("No se pudo parsear headers devueltos en el DSN", exc_info=True)
                    continue
                mid = _message_id_from_headers(embedded)
                if mid:
                    return mid

    return ""


def _parse_dsn(raw_bytes):
    """Extrae (email, action, status, motivo, message_id) del primer bloque
    per-recipient de un DSN. Devuelve None si no es un delivery-status report."""
    msg = email.message_from_bytes(raw_bytes, policy=_default_policy)
    if not msg.is_multipart():
        return None
    original_message_id = _extract_original_message_id(msg)
    for part in msg.walk():
        if part.get_content_type() != "message/delivery-status":
            continue
        payload = part.get_payload()
        blocks = payload if isinstance(payload, list) else [part]
        # El primer bloque son campos del mensaje (Reporting-MTA); los
        # siguientes son por destinatario (Final-Recipient/Action/Status).
        for block in blocks:
            final_recipient = (block.get("Final-Recipient") or "").strip()
            action = (block.get("Action") or "").strip().lower()
            if not final_recipient or not action:
                continue
            if ";" in final_recipient:
                final_recipient = final_recipient.split(";", 1)[1].strip()
            status = (block.get("Status") or "").strip()
            diag = (block.get("Diagnostic-Code") or "").strip()
            return (
                final_recipient.strip("<>").lower(),
                action,
                status,
                diag,
                original_message_id,
            )
    return None


def _matching_send_filter(message_id):
    """Coincidencia tolerante con el Message-ID tal como lo guardamos
    (con o sin corchetes) y sin depender de mayúsculas/minúsculas."""
    return Q(provider_message_id__iexact=message_id) | Q(
        provider_message_id__iexact=f"<{message_id}>"
    )


def process_bounce_mailbox():
    """Procesa los NDR pendientes en BOUNCE_MAILDIR_PATH. Devuelve cuántos se
    han registrado como rebote. No-op si no hay ruta configurada."""
    from apps.subscribers.models import Subscriber
    from apps.campaigns.models import CampaignSend
    from apps.automations.models import AutomationSend
    from .models import EmailBounce

    maildir = getattr(settings, "BOUNCE_MAILDIR_PATH", "") or ""
    if not maildir or not os.path.isdir(maildir):
        return 0

    processed = 0
    for path in _iter_maildir_files(maildir):
        try:
            with open(path, "rb") as fh:
                raw = fh.read()
            parsed = _parse_dsn(raw)
            if parsed is None:
                os.remove(path)  # no es un DSN reconocible
                continue

            addr, action, status, diag, original_message_id = parsed
            if action != "failed":
                # "delayed"/"relayed"/"expanded": no es un rebote definitivo.
                os.remove(path)
                continue

            message_id = _clean_message_id(original_message_id)
            if not message_id:
                # Final-Recipient es contenido de un correo que cualquiera
                # puede falsificar. Sin Message-ID del mensaje original no
                # podemos probar que el rebote corresponda a un envío real.
                logger.info("DSN descartado: sin Message-ID correlacionable (%s)", path)
                os.remove(path)
                continue

            subs = list(Subscriber.objects.filter(email__iexact=addr))
            if not subs:
                os.remove(path)
                continue

            bounce_type = "hard" if status.startswith("5") else "soft"
            reason = (diag or status or "")[:500]

            # NOTA (orden de los cortes): el bloque que sigue se ejecuta solo
            # para NDRs que ya pasaron la correlación por Message-ID, de modo
            # que un NDR falsificado NO puede silenciar a un proveedor entero
            # (mismo principio fail-closed que el resto del módulo).
            if throttle.looks_like_rate_limit(status, diag):
                # Circuito de seguridad SMTP: un rate-limit/reputación
                # (p.ej. 451 4.7.650 de Microsoft) activa la ventana de
                # enfriamiento del GRUPO de dominios de ese proveedor y el
                # scheduler deja de meter sus correos en la cola (ver
                # apps/integrations/throttle.py).
                throttle.trip(addr, status=status, diag=diag)

            # El Message-ID es único por envío (lo genera SMTPSender con
            # secrets.randbits al enviar; criptográficamente impredecible).
            # Exigir que corresponda a un envío real es lo que impide que un
            # NDR falso cambie el estado del suscriptor: el atacante no conoce
            # ni puede predecir el Message-ID de un mensaje enviado a la
            # víctima.
            mid_filter = _matching_send_filter(message_id)
            last_send = (
                CampaignSend.objects.filter(mid_filter, subscriber__in=subs)
                .select_related("subscriber", "campaign")
                .order_by("-sent_at").first()
            )
            last_automation_send = None
            if last_send is None:
                last_automation_send = (
                    AutomationSend.objects.filter(
                        mid_filter, enrollment__subscriber__in=subs
                    )
                    .select_related("enrollment__subscriber")
                    .order_by("-sent_at").first()
                )
            if last_send is None and last_automation_send is None:
                logger.info(
                    "DSN descartado: Message-ID %s no corresponde a ningún envío (%s)",
                    message_id, path,
                )
                os.remove(path)
                continue

            target_subscriber = (
                last_send.subscriber if last_send
                else last_automation_send.enrollment.subscriber
            )
            EmailBounce.objects.create(
                campaign=last_send.campaign if last_send else None,
                subscriber=target_subscriber,
                bounce_type=bounce_type,
                reason=reason,
            )
            if bounce_type == "hard":
                # Un mismo email puede estar en varias listas: un rebote duro
                # del mensaje correlacionado aplica a todas esas filas.
                for sub in subs:
                    if sub.status == "active":
                        sub.status = "bounced"
                        sub.save(update_fields=["status"])
            else:
                # Reincidentes de rebote blando: buzones llenos/ausencias que
                # rebota en cada campaña durante meses también dañan la
                # reputación del remitente y gastan envíos. 3 rebotes blandos
                # en 30 días → dejar de enviarle (solo cuenta rebotes
                # auténticos correlacionados por Message-ID).
                cutoff = timezone.now() - timezone.timedelta(days=30)
                for sub in subs:
                    if sub.status != "active":
                        continue
                    soft_count = EmailBounce.objects.filter(
                        subscriber=sub, bounce_type="soft", bounced_at__gte=cutoff,
                    ).count()
                    if soft_count >= 3:
                        sub.status = "bounced"
                        sub.save(update_fields=["status"])
                        logger.info(
                            "Suscriptor %s (%s) marcado 'bounced' por %s rebotes blandos en 30 días",
                            sub.id, sub.email, soft_count,
                        )
            os.remove(path)
            processed += 1
        except Exception:
            logger.exception("Error procesando rebote %s", path)
            # No se borra: se reintenta en el siguiente tick.
    return processed
