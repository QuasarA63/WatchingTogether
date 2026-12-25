"""
HTTP-эндпоинт MCP-сервера (Streamable HTTP transport).

Сервер работает в stateless-режиме и отвечает обычным JSON (application/json),
без SSE-стримов — это позволяет использовать его на обычном WSGI-хостинге
(beget.ru / Passenger), где долгоживущие соединения и WebSocket недоступны.

Документация протокола: https://modelcontextprotocol.io/specification
"""

import json
import logging
import re

from django.conf import settings
from django.core.exceptions import RequestDataTooBig
from django.http import HttpResponse
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt

from . import tools
from .auth import AuthenticationError, authenticate_request
from .protocol import (
    INTERNAL_ERROR,
    INVALID_PARAMS,
    INVALID_REQUEST,
    JSONRPC_VERSION,
    LATEST_PROTOCOL_VERSION,
    METHOD_NOT_FOUND,
    PARSE_ERROR,
    RESOURCE_NOT_FOUND,
    SUPPORTED_PROTOCOL_VERSIONS,
    UNAUTHORIZED,
    JsonRpcError,
    jsonrpc_error,
    jsonrpc_result,
)

logger = logging.getLogger(__name__)

INSTRUCTIONS = (
    'MCP-сервер проекта «Смотрим вместе» (Watching Together).\n'
    'Даёт доступ к каталогу контента (фильмы, сериалы, музыка), отзывам, группам '
    'и личным объектам пользователя.\n'
    'Публичные инструменты доступны без авторизации. Для инструментов, требующих '
    'пользователя (get_my_profile, get_my_content, add_to_my_content, '
    'get_group_content_comments), передайте заголовок '
    'Authorization: Bearer <MCP-токен или JWT>.'
)

RESOURCE_CONTENT_RE = re.compile(r'^wt://content/(\d+)$')

RESOURCE_TEMPLATES = [
    {
        'uriTemplate': 'wt://content/{content_id}',
        'name': 'Элемент контента',
        'description': 'Подробная информация об элементе контента в формате JSON',
        'mimeType': 'application/json',
    },
]


def _json_response(payload, status=200, headers=None):
    body = json.dumps(payload, ensure_ascii=False, default=str)
    response = HttpResponse(
        body,
        status=status,
        content_type='application/json; charset=utf-8',
    )
    response['Cache-Control'] = 'no-store'
    if headers:
        for key, value in headers.items():
            response[key] = value
    return response


def _accepted_response():
    response = HttpResponse(status=202)
    response['Cache-Control'] = 'no-store'
    return response


def _accept_header_ok(accept):
    if not accept:
        return True
    lower = accept.lower()
    return any(
        token in lower
        for token in ('application/json', 'text/event-stream', '*/*', 'application/*')
    )


def _normalize_origin(origin):
    return (origin or '').strip().rstrip('/').lower()


def _origin_allowed(request):
    """
    Проверка Origin (защита от DNS rebinding, требование MCP spec).

    Запросы без Origin (нативные MCP-клиенты, curl) разрешены.
    """
    origin = request.headers.get('Origin')
    if not origin:
        return True

    configured = list(getattr(settings, 'MCP_ALLOWED_ORIGINS', []) or [])
    if any(item.strip() == '*' for item in configured):
        return True

    allowed = set()
    for item in configured:
        allowed.add(_normalize_origin(item))
    for item in getattr(settings, 'CORS_ALLOWED_ORIGINS', []) or []:
        allowed.add(_normalize_origin(item))
    for host in getattr(settings, 'ALLOWED_HOSTS', []) or []:
        if not host or '*' in host:
            continue
        allowed.add(f'https://{host}'.lower())
        allowed.add(f'http://{host}'.lower())
    try:
        current_host = request.get_host()
        allowed.add(f'https://{current_host}'.lower())
        allowed.add(f'http://{current_host}'.lower())
    except Exception:
        pass

    return _normalize_origin(origin) in allowed


def _is_valid_request_id(value):
    if value is None:
        return True
    if isinstance(value, bool):
        return False
    return isinstance(value, (str, int, float))


@method_decorator(csrf_exempt, name='dispatch')
class MCPView(View):
    """MCP Streamable HTTP endpoint: POST /mcp"""

    def http_method_not_allowed(self, request, *args, **kwargs):
        return _json_response(
            jsonrpc_error(
                None,
                INVALID_REQUEST,
                'Метод не поддерживается. Используйте POST /mcp.',
            ),
            status=405,
            headers={'Allow': 'POST'},
        )

    def post(self, request, *args, **kwargs):
        if not _accept_header_ok(request.headers.get('Accept', '')):
            return _json_response(
                jsonrpc_error(
                    None,
                    INVALID_REQUEST,
                    'Ожидается заголовок Accept: application/json или text/event-stream.',
                ),
                status=406,
            )

        if not _origin_allowed(request):
            return _json_response(
                jsonrpc_error(None, INVALID_REQUEST, 'Origin не разрешён.'),
                status=403,
            )

        content_type = (request.content_type or '').lower()
        if content_type and 'application/json' not in content_type:
            return _json_response(
                jsonrpc_error(
                    None,
                    INVALID_REQUEST,
                    'Content-Type должен быть application/json.',
                ),
                status=415,
            )

        try:
            user = authenticate_request(request)
        except AuthenticationError as exc:
            return _json_response(
                jsonrpc_error(
                    None,
                    UNAUTHORIZED,
                    'Unauthorized',
                    data=str(exc),
                ),
                status=401,
                headers={'WWW-Authenticate': 'Bearer'},
            )

        # MCP-запросы не используют cookie-сессию Django, поэтому
        # выставляем request.user по Bearer-токену (или анонимного).
        request.user = user
        ctx = tools.ToolContext(request, user)

        max_bytes = getattr(settings, 'MCP_MAX_REQUEST_BYTES', 1024 * 1024)
        try:
            body = request.body
        except RequestDataTooBig:
            return _json_response(
                jsonrpc_error(None, INVALID_REQUEST, 'Слишком большой запрос.'),
                status=413,
            )

        if len(body) > max_bytes:
            return _json_response(
                jsonrpc_error(None, INVALID_REQUEST, 'Тело запроса слишком большое.'),
                status=413,
            )

        if not body:
            return _json_response(
                jsonrpc_error(None, PARSE_ERROR, 'Пустое тело запроса.'),
                status=400,
            )

        try:
            message = json.loads(body.decode('utf-8'))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return _json_response(
                jsonrpc_error(None, PARSE_ERROR, 'Ошибка разбора JSON.'),
                status=400,
            )

        if isinstance(message, list):
            return self._handle_batch(message, ctx)

        response = self._handle_message(message, ctx)
        if response is None:
            return _accepted_response()
        return _json_response(response)

    def _handle_batch(self, messages, ctx):
        if not messages:
            return _json_response(
                jsonrpc_error(None, INVALID_REQUEST, 'Пустой batch-запрос.'),
                status=400,
            )
        responses = []
        for item in messages:
            response = self._handle_message(item, ctx)
            if response is not None:
                responses.append(response)
        if not responses:
            return _accepted_response()
        return _json_response(responses)

    def _handle_message(self, message, ctx):
        if not isinstance(message, dict):
            return jsonrpc_error(
                None, INVALID_REQUEST, 'Запрос должен быть JSON-объектом.'
            )

        has_id = 'id' in message
        request_id = message.get('id')

        if has_id and not _is_valid_request_id(request_id):
            return jsonrpc_error(None, INVALID_REQUEST, 'Некорректный id запроса.')

        if message.get('jsonrpc') != JSONRPC_VERSION:
            return jsonrpc_error(
                request_id if has_id else None,
                INVALID_REQUEST,
                'Поле jsonrpc должно быть "2.0".',
            )

        method = message.get('method')
        if not isinstance(method, str) or not method:
            return jsonrpc_error(
                request_id if has_id else None,
                INVALID_REQUEST,
                'Не указано имя метода.',
            )

        params = message.get('params')
        if params is None:
            params = {}
        elif not isinstance(params, dict):
            if not has_id:
                return None
            return jsonrpc_error(
                request_id, INVALID_PARAMS, 'Параметр params должен быть объектом.'
            )

        # Уведомления (без id) не требуют ответа.
        if not has_id:
            self._handle_notification(method, params)
            return None

        try:
            result = self._dispatch(method, params, ctx)
        except JsonRpcError as exc:
            return jsonrpc_error(request_id, exc.code, exc.message, exc.data)
        except tools.InvalidParamsError as exc:
            return jsonrpc_error(request_id, INVALID_PARAMS, str(exc))
        except Exception:
            logger.exception('MCP request "%s" failed', method)
            return jsonrpc_error(
                request_id, INTERNAL_ERROR, 'Внутренняя ошибка сервера.'
            )

        return jsonrpc_result(request_id, result)

    def _handle_notification(self, method, params):
        # Сервер stateless, поэтому notifications/initialized и
        # notifications/cancelled не требуют действий.
        logger.debug('MCP notification received: %s', method)

    def _dispatch(self, method, params, ctx):
        if method == 'initialize':
            return self._initialize(params)
        if method == 'ping':
            return {}
        if method == 'tools/list':
            return {'tools': tools.list_tool_definitions()}
        if method == 'tools/call':
            name = params.get('name')
            arguments = params.get('arguments', {})
            if arguments is None:
                arguments = {}
            if not isinstance(arguments, dict):
                raise JsonRpcError(
                    INVALID_PARAMS, 'Поле arguments должно быть объектом.'
                )
            return tools.execute_tool(name, arguments, ctx)
        if method == 'resources/list':
            return {'resources': []}
        if method == 'resources/templates/list':
            return {'resourceTemplates': RESOURCE_TEMPLATES}
        if method == 'resources/read':
            return self._read_resource(params, ctx)

        raise JsonRpcError(METHOD_NOT_FOUND, f'Метод не найден: {method}')

    def _initialize(self, params):
        requested = params.get('protocolVersion')
        if requested in SUPPORTED_PROTOCOL_VERSIONS:
            protocol_version = requested
        else:
            protocol_version = LATEST_PROTOCOL_VERSION

        return {
            'protocolVersion': protocol_version,
            'capabilities': {
                'tools': {'listChanged': False},
                'resources': {'subscribe': False, 'listChanged': False},
            },
            'serverInfo': {
                'name': getattr(settings, 'MCP_SERVER_NAME', 'watching-together'),
                'title': 'Смотрим вместе',
                'version': getattr(settings, 'MCP_SERVER_VERSION', '1.0.0'),
            },
            'instructions': INSTRUCTIONS,
        }

    def _read_resource(self, params, ctx):
        uri = params.get('uri')
        if not isinstance(uri, str) or not uri:
            raise JsonRpcError(INVALID_PARAMS, 'Не передан параметр uri.')

        match = RESOURCE_CONTENT_RE.match(uri)
        if not match:
            raise JsonRpcError(
                RESOURCE_NOT_FOUND, 'Ресурс не найден.', data={'uri': uri}
            )

        data = tools.get_content_resource(ctx, int(match.group(1)))
        if data is None:
            raise JsonRpcError(
                RESOURCE_NOT_FOUND, 'Ресурс не найден.', data={'uri': uri}
            )

        return {
            'contents': [
                {
                    'uri': uri,
                    'mimeType': 'application/json',
                    'text': json.dumps(data, ensure_ascii=False, indent=2, default=str),
                }
            ]
        }
