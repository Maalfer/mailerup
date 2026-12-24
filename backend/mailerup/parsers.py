"""Parser JSON reforzado: solo acepta charset ausente o UTF-8.

DRF 3.17.1 delegaba el decodificado del cuerpo en el códec que el cliente
nombrara en el charset del Content-Type (`codecs.getreader(encoding)`), y
Python registra códecs bytes->bytes como `bz2_codec`: una petición anónima
de ~1 KB con `charset=bz2_codec` se descomprimía en memoria en miles de
millones de caracteres (CWE-409/CWE-400). En el despliegue documentado
(1 worker uvicorn para toda la instancia, VPS de 1 GB de RAM) eso tumba el
panel y el formulario público durante ~2 minutos por petición, con muertes
OOM intermitentes — DoS total. Corregido upstream en DRF 3.18.2 (que
MailUp fija en requirements.txt); este parser es defensa en profundidad
ante regresiones: rechaza con 415 cualquier charset que no sea UTF-8 en
lugar de decodificarlo con códecs arbitrarios.
"""
from rest_framework.exceptions import ParseError
from rest_framework.parsers import JSONParser


class SafeJSONParser(JSONParser):
    def parse(self, stream, media_type=None, parser_context=None):
        parser_context = parser_context or {}
        encoding = parser_context.get("encoding") or "utf-8"
        if encoding.lower().replace("-", "").replace("_", "") != "utf8":
            raise ParseError("Charset no soportado: envía el cuerpo como UTF-8.")
        return super().parse(stream, media_type, {**parser_context, "encoding": "utf-8"})
