"""
Константы и вспомогательные функции JSON-RPC 2.0 / MCP.
"""

JSONRPC_VERSION = '2.0'

# Поддерживаемые версии MCP (Streamable HTTP transport).
LATEST_PROTOCOL_VERSION = '2025-06-18'
SUPPORTED_PROTOCOL_VERSIONS = ('2025-06-18', '2025-03-26', '2024-11-05')

# Коды ошибок JSON-RPC 2.0
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

# Серверные коды ошибок MCP
UNAUTHORIZED = -32001
RESOURCE_NOT_FOUND = -32002


class JsonRpcError(Exception):
    """Ошибка протокола JSON-RPC."""

    def __init__(self, code, message, data=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


def jsonrpc_result(request_id, result):
    """Сформировать успешный JSON-RPC-ответ."""
    return {
        'jsonrpc': JSONRPC_VERSION,
        'id': request_id,
        'result': result,
    }


def jsonrpc_error(request_id, code, message, data=None):
    """Сформировать JSON-RPC-ответ с ошибкой."""
    error = {'code': code, 'message': message}
    if data is not None:
        error['data'] = data
    return {
        'jsonrpc': JSONRPC_VERSION,
        'id': request_id,
        'error': error,
    }
