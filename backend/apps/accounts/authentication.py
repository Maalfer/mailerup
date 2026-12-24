import logging

from django.utils import timezone
from rest_framework import authentication, exceptions
from rest_framework_simplejwt.authentication import JWTAuthentication

logger = logging.getLogger(__name__)


class CookieJWTAuthentication(JWTAuthentication):
    """Reads the JWT access token from the 'access' HttpOnly cookie instead of the Authorization header."""

    def authenticate(self, request):
        raw_token = request.COOKIES.get('access')
        if raw_token is None:
            return None
        validated_token = self.get_validated_token(raw_token)
        return self.get_user(validated_token), validated_token


class ApiKeyAuthentication(authentication.BaseAuthentication):
    """Authenticates opted-in views via `Authorization: Bearer <key>` (subscriber
    creation, campaign management — any view that lists this in
    `authentication_classes`).

    The raw key is SHA-256 hashed and matched against an active ApiKey. The key's
    owner becomes request.user (mapping to the shared admin owner), so it has the
    same access as that user over whichever views accept it. Returns None if
    no Bearer header is present so the request falls through to a normal 401."""

    keyword = "Bearer"

    def authenticate(self, request):
        auth = authentication.get_authorization_header(request).split()
        if not auth or auth[0].lower() != self.keyword.lower().encode():
            return None
        if len(auth) != 2:
            raise exceptions.AuthenticationFailed("Cabecera Authorization inválida.")

        from .models import ApiKey, hash_api_key

        try:
            raw = auth[1].decode()
        except UnicodeDecodeError:
            # Bytes no-UTF8 en la cabecera: 401, no un 500 sin controlar.
            raise exceptions.AuthenticationFailed("API key inválida.")
        hashed = hash_api_key(raw)
        key = (
            ApiKey.objects.filter(hashed_key=hashed, is_active=True)
            .select_related("user", "created_by")
            .first()
        )
        if key is None:
            raise exceptions.AuthenticationFailed("API key inválida o revocada.")
        if not key.user.is_active:
            raise exceptions.AuthenticationFailed("API key inválida o revocada.")
        # Offboarding completo (completa a e2e25e8): el dueño de los datos es
        # SIEMPRE el admin compartido (get_admin_user()), que sigue activo
        # aunque se dé de baja al administrador que creó la clave. La clave
        # muere con su creador: borrado (CASCADE), desactivación o descenso a
        # no-admin. Sin creador (claves anteriores al backfill que se hubieran
        # colado) → rechazada: fail-closed.
        creator = key.created_by
        if creator is None or not creator.is_active or not creator.is_staff:
            logger.warning(
                "API key %s rechazada: su creador (id=%s) está de baja o sin rol admin.",
                key.prefix, key.created_by_id,
            )
            raise exceptions.AuthenticationFailed("API key inválida o revocada.")

        # update() avoids auto_now churn and races on the row.
        ApiKey.objects.filter(pk=key.pk).update(last_used_at=timezone.now())
        return (key.user, key)

    def authenticate_header(self, request):
        return self.keyword
