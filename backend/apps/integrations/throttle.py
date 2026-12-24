"""Circuito de seguridad SMTP: corta el envío a proveedores que nos rechazan.

Cuando Postfix devuelve un NDR con error de reputación/rate-limit (p.ej.
``451 4.7.650 — rate limited due to IP reputation`` de Microsoft), ``trip()``
activa una ventana de enfriamiento para TODO el grupo de dominios de ese
proveedor (hotmail/outlook/live/msn...). Mientras la ventana esté activa, el
scheduler OMITE esos destinatarios: ni siquiera se intenta el envío, así no
entra nada en la cola de Postfix y la IP no se castiga a sí misma con
reintentos que empeoran la reputación.

Máquina de estados por grupo de proveedor:

    COOLDOWN (24h por defecto, sin envíos)
        │  expira
        ▼
    SONDA (≤ PROBE_MAX envíos durante PROBE_HOURS)
        │  sin NDR de rate-limit antes de expirar
        ▼
    ABIERTO (tráfico normal; el estado se limpia)

Si durante el cooldown o la sonda vuelve un NDR de rate-limit, ``trip()``
renueva el cooldown y volvemos a empezar. La sonda limita el daño de la
"fase de prueba": si el proveedor sigue limitando, como mucho se colan
PROBE_MAX mensajes (que además caducan en la cola en ≤1h) en vez de una
ráfaga completa. El sistema se auto-repara sin intervención manual y sin
bucles que degraden la reputación con el paso de los meses.

Estado en un fichero JSON (``THROTTLE_STATE_PATH``): sin dependencias, se
lee en cada envío y sobrevive a reinicios.
"""
import json
import logging
import os
import threading
import time

from django.conf import settings

log = logging.getLogger(__name__)

# Fichero de estado. Puede configurarse en settings (THROTTLE_STATE_PATH);
# por defecto <BASE_DIR>/data/smtp_throttle.json.
STATE_PATH = getattr(
    settings, "THROTTLE_STATE_PATH",
    os.path.join(str(getattr(settings, "BASE_DIR", "/opt/mailerup/backend")), "data", "smtp_throttle.json"),
)
# Horas de enfriamiento por defecto cuando un proveedor nos rate-limita.
DEFAULT_COOLDOWN_HOURS = getattr(settings, "THROTTLE_COOLDOWN_HOURS", 24)
# Sonda de re-apertura: cuántos envíos y durante cuántas horas. PROBE_HOURS
# debe superar el maximal_queue_lifetime de Postfix: el NDR de un envío de
# sonda debe llegar ANTES de que la sonda expire, para poder re-cortar a tiempo.
PROBE_MAX = int(getattr(settings, "THROTTLE_PROBE_MAX", 10))
PROBE_HOURS = float(getattr(settings, "THROTTLE_PROBE_HOURS", 1.5))

# Grupos de proveedor → sufijos de dominio (comparamos por componente del
# dominio, p.ej. "hotmail" cubre hotmail.com/.es/.com.mx...). Todo lo que no
# encaje en ningún grupo forma un grupo propio por dominio exacto: un
# proveedor minoritario que falle no debe cortar el correo del resto.
PROVIDER_DOMAINS = {
    "microsoft": {"hotmail", "outlook", "live", "msn", "passport"},
    "google": {"gmail", "googlemail"},
    "yahoo": {"yahoo", "ymail", "rocketmail"},
    "apple": {"icloud", "me", "mac"},
    "proton": {"proton", "protonmail", "pm"},
}

_lock = threading.Lock()


# ── Circuito local (SMTP de la propia máquina) ──────────────────────────────
# Si el postfix local se cae o rechaza la autenticación, cada intento falla:
# sin este corte, campañas enteras "se envían" a un buzón roto (pérdida
# silenciosa) y las automatizaciones reintentan sin fin. Tras
# LOCAL_ERROR_THRESHOLD fallos consecutivos se pausa TODO el envío durante
# LOCAL_PAUSE_HOURS (el watchdog avisa); el primer envío con éxito reabre.
LOCAL_ERROR_THRESHOLD = int(getattr(settings, "THROTTLE_LOCAL_ERROR_THRESHOLD", 15))
LOCAL_PAUSE_HOURS = float(getattr(settings, "THROTTLE_LOCAL_PAUSE_HOURS", 2))
LOCAL_KEY = "__local__"

# ── Heartbeat del scheduler ─────────────────────────────────────────────────
# El scheduler escribe aquí en cada tick; el watchdog avisa si el fichero
# envejece (hilo muerto / proceso colgado sin que systemd lo note).
HEARTBEAT_PATH = os.path.join(os.path.dirname(STATE_PATH), "scheduler_heartbeat.json")


def _load_full_state():
    try:
        with open(STATE_PATH, encoding="utf-8") as fh:
            raw = json.load(fh)
        if not isinstance(raw, dict):
            return {}
        return raw
    except FileNotFoundError:
        return {}
    except Exception:
        log.exception("Estado de throttle ilegible (%s); se ignora", STATE_PATH)
        return {}


def _save_full_state(raw):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(raw, fh, indent=2)
    os.replace(tmp, STATE_PATH)


def _load_state():
    return _load_full_state().get("groups", {})


def _save_state(groups):
    raw = _load_full_state()
    raw["groups"] = groups
    _save_full_state(raw)


def local_paused():
    """(pausado, motivo) — circuito por fallos locales de SMTP."""
    raw = _load_full_state()
    entry = raw.get(LOCAL_KEY) or {}
    until = float(entry.get("until", 0))
    if time.time() < until:
        mins = int((until - time.time()) / 60)
        return True, f"SMTP local en pausa ~{mins}min tras {entry.get('consecutive', '?')} errores: {entry.get('last_error', '')[:120]}"
    return False, None


def record_send_result(ok, err=""):
    """Registrar el resultado de un intento de envío real (éxito o excepción).
    Encadena fallos consecutivos y abre el circuito local al superar el umbral."""
    with _lock:
        raw = _load_full_state()
        entry = raw.get(LOCAL_KEY) or {}
        if ok:
            if entry.get("consecutive"):
                log.info("SMTP local: envío correcto tras %s errores consecutivos; circuito reabierto", entry["consecutive"])
            raw[LOCAL_KEY] = {"consecutive": 0, "until": 0, "last_error": ""}
            _save_full_state(raw)
            return
        consecutive = int(entry.get("consecutive", 0)) + 1
        entry["consecutive"] = consecutive
        entry["last_error"] = (err or "")[:300]
        if consecutive >= LOCAL_ERROR_THRESHOLD and time.time() >= float(entry.get("until", 0)):
            entry["until"] = time.time() + LOCAL_PAUSE_HOURS * 3600
            log.critical(
                "SMTP LOCAL EN PAUSA %.0fh: %s fallos consecutivos (último: %s). "
                "Revisa postfix/dovecot — el watchdog también avisará.",
                LOCAL_PAUSE_HOURS, consecutive, entry["last_error"][:120],
            )
        raw[LOCAL_KEY] = entry
        _save_full_state(raw)


def heartbeat(note=""):
    """Marca de vida del scheduler (fichero aparte, nunca toca el circuito)."""
    try:
        os.makedirs(os.path.dirname(HEARTBEAT_PATH), exist_ok=True)
        tmp = HEARTBEAT_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"ts": time.time(), "note": note}, fh)
        os.replace(tmp, HEARTBEAT_PATH)
    except Exception:
        log.exception("No se pudo escribir el heartbeat del scheduler")


def heartbeat_age_seconds():
    try:
        with open(HEARTBEAT_PATH, encoding="utf-8") as fh:
            return max(0, time.time() - float(json.load(fh).get("ts", 0)))
    except Exception:
        return None  # nunca escrito



def _parts_of(domain):
    """'mail.hotmail.co.uk' → {'mail','hotmail'} (descarta TLDs genéricos)."""
    tlds = {"com", "es", "org", "net", "mx", "co", "uk", "de", "fr", "it", "ar", "cl", "pe", "info", "online", "site"}
    return {p for p in domain.lower().rstrip(".").split(".") if p and p not in tlds}


def domain_group(email):
    """Devuelve (grupo, dominio). 'x@hotmail.com' → ('microsoft', 'hotmail.com')."""
    domain = email.rsplit("@", 1)[-1].strip().lower()
    parts = _parts_of(domain)
    for group, suffixes in PROVIDER_DOMAINS.items():
        if parts & suffixes:
            return group, domain
    # Proveedor minoritario: grupo propio por dominio exacto.
    return domain, domain


def looks_like_rate_limit(status, diag=""):
    """True si el DSN es un rate-limit/reputación (no un rebote normal).

    Cubre 4.7.650 (Microsoft IP reputation), 4.7.x en general y mensajes
    explícitos de 'rate limited' / 'IP reputation'. Otros soft bounces
    temporales (4.2.2 buzón lleno, 4.4.1 timeout puntual...) NO cortan nada.
    """
    text = f"{status} {diag}".lower()
    if status.startswith("4.7."):
        return True
    return any(k in text for k in (
        "rate limited", "rate limit", "ip reputation", "4.7.650",
        "temporarily rate", "too many connections", "try again later",
    ))


def is_throttled(email):
    """(activo, motivo) — lectura pura, sin efectos. Para diagnóstico/tests."""
    group, _ = domain_group(email)
    with _lock:
        entry = _load_state().get(group)
    if not entry:
        return False, None
    until = float(entry.get("until", 0))
    if time.time() >= until:
        # ¿Sonda activa? Sigue permitido enviar (hasta PROBE_MAX): aquí solo
        # informamos del cooldown estricto.
        probe_until = float((entry.get("probe") or {}).get("until", 0))
        if probe_until and time.time() < probe_until:
            return False, None
        return False, None
    mins = int((until - time.time()) / 60)
    return True, f"{group} en cooldown ~{mins}min: {entry.get('reason', '')}"


def admission(email):
    """Portero del envío. Devuelve (permitido, motivo, en_sonda).

    Llamar UNA VEZ por cada envío que se vaya a intentar (consume cupo de
    sonda). Gestiona las transiciones cooldown → sonda → abierto de forma
    perezosa, con persistencia en disco. El circuito LOCAL (postfix caído)
    tiene prioridad sobre todo lo demás.
    """
    paused, pause_reason = local_paused()
    if paused:
        return False, pause_reason, False
    group, _ = domain_group(email)
    now = time.time()
    with _lock:
        groups = _load_state()
        entry = groups.get(group)
        if not entry:
            return True, None, False

        until = float(entry.get("until", 0))
        if now < until:
            mins = int((until - now) / 60)
            return False, f"{group} en cooldown ~{mins}min: {entry.get('reason', '')}", False

        # Cooldown caducado → abrir SONDA (o seguir en la ya iniciada).
        probe = entry.get("probe") or {}
        probe_until = float(probe.get("until", 0))
        if not probe or probe_until < now:
            # Sonda expirada sin NDR de rate-limit → entregas OK → ABIERTO.
            if probe:
                groups.pop(group, None)
                _save_state(groups)
                log.info("SMTP THROTTLE: sonda de '%s' completada sin fallos; tráfico reabierto", group)
                return True, None, False
            entry["probe"] = {"until": now + PROBE_HOURS * 3600, "allowed": PROBE_MAX, "sent": 0}
            _save_state(groups)
            probe = entry["probe"]
            log.info("SMTP THROTTLE: cooldown de '%s' expirado; abriendo sonda (≤%s envíos / %.1fh)", group, PROBE_MAX, PROBE_HOURS)

        if int(probe.get("sent", 0)) >= int(probe.get("allowed", PROBE_MAX)):
            mins = int((probe_until - now) / 60)
            return False, f"{group} en sonda agotada (esperando verificación, ~{mins}min)", False

        probe["sent"] = int(probe.get("sent", 0)) + 1
        _save_state(groups)
        return True, None, True


def trip(email, status="", diag="", hours=None):
    """Activa/renueva el cooldown del grupo de ese destinatario y cancela
    cualquier sonda en curso (los envíos de sonda han fallado)."""
    group, domain = domain_group(email)
    hours = float(hours or DEFAULT_COOLDOWN_HOURS)
    reason_bits = [b for b in (status, (diag or "").replace("\n", " ")[:160]) if b]
    reason = " | ".join(reason_bits) or "rate limit"
    with _lock:
        groups = _load_state()
        prev = groups.get(group, {})
        until = time.time() + hours * 3600
        if float(prev.get("until", 0)) >= until:  # ya cubre más tiempo
            return
        groups[group] = {
            "until": until,
            "since": prev.get("since") or int(time.time()),
            "trips": int(prev.get("trips", 0)) + 1,
            "reason": reason,
            "sample_domain": domain,
            # Sin 'probe': la sonda queda cancelada por el nuevo cooldown.
        }
        _save_state(groups)
    log.warning(
        "SMTP THROTTLE activado: grupo '%s' sin envíos durante %.0fh (%s)",
        group, hours, reason,
    )


def release(email_or_group):
    """Desactiva manualmente el cooldown de un grupo ('microsoft') o dominio."""
    group, _ = domain_group(email_or_group if "@" in email_or_group else f"x@{email_or_group}")
    with _lock:
        groups = _load_state()
        if groups.pop(group, None) is not None:
            _save_state(groups)
    log.info("SMTP THROTTLE liberado: grupo '%s'", group)


def status():
    """Estado actual legible (para diagnóstico/admin)."""
    now = time.time()
    out = {}
    with _lock:
        raw = _load_full_state()
    local = raw.get(LOCAL_KEY) or {}
    if local.get("consecutive") or time.time() < float(local.get("until", 0)):
        out["smtp_local"] = {
            "errores_consecutivos": local.get("consecutive", 0),
            "pausado": time.time() < float(local.get("until", 0)),
            "ultimo_error": (local.get("last_error") or "")[:200],
        }
    groups = raw.get("groups", {})
    for group, entry in groups.items():
        info = {}
        remaining_min = int((float(entry.get("until", 0)) - now) / 60)
        if remaining_min > 0:
            info["cooldown_min_restantes"] = remaining_min
        probe = entry.get("probe") or {}
        probe_until = float(probe.get("until", 0))
        if probe and probe_until > now:
            info["sonda"] = {
                "min_restantes": int((probe_until - now) / 60),
                "enviados": probe.get("sent", 0),
                "permitidos": probe.get("allowed", PROBE_MAX),
            }
        info["trips"] = entry.get("trips", 0)
        info["motivo"] = entry.get("reason", "")
        info["desde"] = entry.get("since")
        if info:
            out[group] = info
    return out
