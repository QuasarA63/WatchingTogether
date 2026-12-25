#!/usr/bin/env python3
"""
Stdio-прокси для MCP-сервера «Смотрим вместе».

Позволяет локальным MCP-клиентам (Claude Desktop, Cursor и др.), которые
поддерживают только stdio-транспорт, работать с удалённым MCP-эндпоинтом
проекта (Streamable HTTP, POST /mcp).

Читает JSON-RPC сообщения построчно из stdin и отправляет их POST-запросом
на удалённый сервер, ответы (по одному JSON на строку) пишет в stdout.

Пример настройки Claude Desktop (claude_desktop_config.json):

{
  "mcpServers": {
    "watching-together": {
      "command": "python",
      "args": ["E:/path/to/WatchingTogether/scripts/mcp_stdio_proxy.py"],
      "env": {
        "WT_MCP_URL": "https://wt.larimaritgroup.ru/mcp",
        "WT_MCP_TOKEN": "wtmcp_..."
      }
    }
  }
}
"""

import argparse
import json
import os
import sys

import requests

DEFAULT_URL = 'https://wt.larimaritgroup.ru/mcp'
DEFAULT_TIMEOUT = 60


def _extract_request_id(message):
    if isinstance(message, dict):
        return message.get('id')
    return None


def _write_message(payload):
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, separators=(',', ':')))
    sys.stdout.write('\n')
    sys.stdout.flush()


def _parse_sse(text):
    """Извлечь JSON-сообщения из SSE-ответа (если сервер вернёт text/event-stream)."""
    messages = []
    data_lines = []
    for line in text.splitlines():
        if line.startswith('data:'):
            data_lines.append(line[5:].lstrip())
        elif line.strip() == '' and data_lines:
            chunk = '\n'.join(data_lines)
            data_lines = []
            try:
                messages.append(json.loads(chunk))
            except json.JSONDecodeError:
                pass
    if data_lines:
        chunk = '\n'.join(data_lines)
        try:
            messages.append(json.loads(chunk))
        except json.JSONDecodeError:
            pass
    return messages


def main():
    parser = argparse.ArgumentParser(description='Stdio-прокси к удалённому MCP-серверу')
    parser.add_argument('--url', default=os.environ.get('WT_MCP_URL', DEFAULT_URL))
    parser.add_argument('--token', default=os.environ.get('WT_MCP_TOKEN', ''))
    parser.add_argument(
        '--timeout',
        type=int,
        default=int(os.environ.get('WT_MCP_TIMEOUT', DEFAULT_TIMEOUT)),
    )
    args = parser.parse_args()

    headers = {
        'Content-Type': 'application/json',
        'Accept': 'application/json, text/event-stream',
    }
    if args.token:
        headers['Authorization'] = f'Bearer {args.token}'

    session = requests.Session()

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue

        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            _write_message({
                'jsonrpc': '2.0',
                'id': None,
                'error': {'code': -32700, 'message': 'Ошибка разбора JSON.'},
            })
            continue

        try:
            response = session.post(
                args.url,
                data=line.encode('utf-8'),
                headers=headers,
                timeout=args.timeout,
            )
        except requests.RequestException as exc:
            print(f'[mcp-stdio-proxy] Ошибка запроса к {args.url}: {exc}', file=sys.stderr)
            _write_message({
                'jsonrpc': '2.0',
                'id': _extract_request_id(message),
                'error': {'code': -32603, 'message': f'Ошибка соединения с MCP-сервером: {exc}'},
            })
            continue

        if response.status_code == 202 or not response.text.strip():
            continue

        content_type = response.headers.get('Content-Type', '')
        if 'text/event-stream' in content_type:
            for item in _parse_sse(response.text):
                _write_message(item)
            continue

        try:
            payload = response.json()
        except ValueError:
            print(
                f'[mcp-stdio-proxy] Некорректный ответ ({response.status_code}): '
                f'{response.text[:500]}',
                file=sys.stderr,
            )
            _write_message({
                'jsonrpc': '2.0',
                'id': _extract_request_id(message),
                'error': {'code': -32603, 'message': 'Некорректный ответ MCP-сервера.'},
            })
            continue

        if isinstance(payload, list):
            for item in payload:
                _write_message(item)
        else:
            _write_message(payload)


if __name__ == '__main__':
    main()
