"""Read and write keys in the project ``.env`` file at runtime.

Used to persist SMTP credentials to ``.env`` (instead of the database) when an
admin saves them from the web UI. Values are also pushed into ``os.environ`` so
the change takes effect in the current process without a restart; other server
processes pick up the change because the senders read the ``.env`` file fresh.

The ``.env`` lives at ``BASE_DIR/.env`` — the same path Django reads on startup
(see ``settings/base.py``) — and is gitignored, so it survives ``update.sh``.
"""
import os
import re
from pathlib import Path

from django.conf import settings

ENV_PATH = Path(settings.BASE_DIR) / ".env"

_KEY_RE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=")


def _strip_quotes(value):
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1]
    return value


def read_env_file():
    """Parse the ``.env`` file into a dict (quotes stripped). Missing file → {}."""
    data = {}
    if not ENV_PATH.exists():
        return data
    for raw in ENV_PATH.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):]
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        data[key.strip()] = _strip_quotes(val)
    return data


# Solo estas claves pueden escribirse desde la UI (ajustes SMTP del admin).
# Allow-list: impide que un valor manipulado intente crear/sobrescribir otras
# variables sensibles del entorno (SECRET_KEY, DATABASE_URL, ALLOWED_HOSTS…).
_WRITABLE_KEYS = {
    "SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_PASSWORD",
    "SMTP_USE_TLS", "SMTP_USE_SSL", "SMTP_CA_FILE",
}

_VALID_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _to_str(value):
    if isinstance(value, bool):
        return "True" if value else "False"
    return "" if value is None else str(value)


_LINE_SEPARATORS = ("\r", "\n", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029")


def _validate_env_value(key, raw):
    """Rechaza valores que romperían la integridad del .env.

    El fichero se relee con ``str.splitlines()`` (aquí y en django-environ),
    que reconoce separadores Unicode más allá de \\n/\\r (p. ej. U+2028). Si un
    valor los contiene, una sola línea física se interpreta como varias al
    releer y permitiría inyectar/sobrescribir variables arbitrarias
    (SECRET_KEY, DATABASE_URL...). También rechazamos la comilla simple porque
    el escritor usa comillas simples sin escape.
    """
    if not isinstance(raw, str):
        raise ValueError(f"Valor inválido para {key}: debe ser texto.")
    if any(sep in raw for sep in _LINE_SEPARATORS):
        raise ValueError(
            f"Valor inválido para {key}: no puede contener saltos de línea."
        )
    # Defensa en profundidad: splitlines() es la referencia real del parser.
    parts = raw.splitlines()
    if len(parts) > 1 or (len(parts) == 1 and parts[0] != raw) or (len(parts) == 0 and raw != ""):
        raise ValueError(
            f"Valor inválido para {key}: no puede contener saltos de línea."
        )
    if "'" in raw:
        raise ValueError(
            f"Valor inválido para {key}: no puede contener comillas simples."
        )
    if "\x00" in raw:
        raise ValueError(
            f"Valor inválido para {key}: contiene caracteres no permitidos."
        )


def update_env(mapping):
    """Insert/replace the given keys in ``.env`` and in ``os.environ``.

    String values are single-quoted in the file so spaces and special chars
    (``#``, ``=`` …) in SMTP passwords survive round-trips. Other lines and
    comments in the file are left untouched.

    Por seguridad, solo se aceptan claves de ``_WRITABLE_KEYS`` y valores sin
    separadores de línea: cualquier separador reconocido por ``splitlines()``
    permitiría escribir una segunda entrada en el ``.env`` y, al releerlo,
    inyectar/sobrescribir variables arbitrarias (p. ej. ``SECRET_KEY``). Es una
    frontera de integridad de la configuración.
    """
    lines = []
    if ENV_PATH.exists():
        lines = ENV_PATH.read_text(encoding="utf-8").splitlines()

    positions = {}
    for i, line in enumerate(lines):
        m = _KEY_RE.match(line)
        if m:
            positions[m.group(1)] = i

    for key, value in mapping.items():
        if not _VALID_KEY_RE.match(key) or key not in _WRITABLE_KEYS:
            raise ValueError(f"Clave de entorno no permitida: {key!r}")
        raw = _to_str(value)
        _validate_env_value(key, raw)
        os.environ[key] = raw
        file_line = f"{key}='{raw}'"
        if key in positions:
            lines[positions[key]] = file_line
        else:
            lines.append(file_line)

    content = "\n".join(lines).rstrip("\n") + "\n"
    ENV_PATH.write_text(content, encoding="utf-8")
