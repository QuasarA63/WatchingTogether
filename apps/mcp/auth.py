"""
Аутентификация MCP-запросов.

Поддерживаются два типа Bearer-токенов:
- персональные MCP-токены (префикс wtmcp_), хранящиеся в БД в виде хеша;
- обычные JWT access-токены REST API (djangorestframework-simplejwt).
"""

from django.contrib.auth.models import AnonymousUser
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError

from .models import MCPToken


class AuthenticationError(Exception):
    """Не удалось аутентифицировать запрос по переданному заголовку."""


def authenticate_request(request):
    """
    Определить пользователя по заголовку Authorization: Bearer <token>.

    Без заголовка возвращает AnonymousUser (публичные инструменты и
    рукопожатие MCP доступны без авторизации). Если заголовок передан,
    но токен недействителен — выбрасывает AuthenticationError.
    """
    header = request.headers.get('Authorization') or request.META.get('HTTP_AUTHORIZATION', '')
    if not header:
        return AnonymousUser()

    parts = header.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != 'bearer' or not parts[1].strip():
        raise AuthenticationError('Ожидается заголовок Authorization: Bearer <токен>.')

    raw_token = parts[1].strip()

    if raw_token.startswith(MCPToken.TOKEN_PREFIX):
        user = MCPToken.authenticate(raw_token)
        if user is None:
            raise AuthenticationError('Недействительный или отключённый MCP-токен.')
        return user

    # JWT access-токен REST API
    authenticator = JWTAuthentication()
    try:
        result = authenticator.authenticate(request)
    except (InvalidToken, TokenError, AuthenticationFailed) as exc:
        raise AuthenticationError('Недействительный или просроченный токен.') from exc

    if result is None:
        raise AuthenticationError('Не удалось определить пользователя по токену.')

    user, _validated_token = result
    return user
