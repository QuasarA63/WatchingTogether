# MCP-сервер «Смотрим вместе»

MCP (Model Context Protocol) сервер даёт внешним AI-моделям и AI-клиентам
(Claude Desktop, Claude Code, Cursor, MCP Inspector и др.) доступ к контенту
проекта: каталогу фильмов/сериалов/музыки, отзывам, группам и личным объектам
пользователя.

Реализация не требует новых зависимостей и работает на обычном WSGI-хостинге
(beget.ru / Passenger): транспорт — **Streamable HTTP** в stateless-режиме,
ответы отдаются обычным JSON (`application/json`), без SSE-стримов и WebSocket.

## Эндпоинт

```
POST https://wt.larimaritgroup.ru/mcp
```

Также доступны алиасы `/mcp/` и `/api/mcp`. Метод `GET` не поддерживается
(сервер не открывает SSE-поток) и возвращает `405 Method Not Allowed`.

Формат — JSON-RPC 2.0. Поддерживаются версии протокола MCP:
`2025-06-18` (последняя), `2025-03-26`, `2024-11-05`.

## Аутентификация

Публичные инструменты (`list_categories`, `list_genres`, `search_content`,
`get_content`, `get_content_children`, `list_reviews`, `list_groups`,
`get_group`) доступны **без авторизации**.

Инструменты, работающие от имени пользователя (`get_my_profile`,
`get_my_content`, `add_to_my_content`, `get_group_content_comments`), требуют
заголовок:

```
Authorization: Bearer <токен>
```

Поддерживаются два вида токенов:

1. **Персональный MCP-токен** (рекомендуется для внешних AI-клиентов).
   Долгоживущий, хранится в БД только в виде SHA-256 хеша. Создаётся в профиле
   пользователя в карточке «MCP-токены для AI-помощников» (или командой
   `python manage.py create_mcp_token <username> --name "Claude Desktop"`).

   Сырой токен (`wtmcp_...`) показывается один раз — сохраните его.
   В профиле доступны список своих токенов (название, префикс, дата создания,
   последнее использование, статус), отключение без удаления и готовый сниппет
   подключения. Лимит — 10 активных токенов на пользователя. Деактивировать
   токен можно также в Django-админке (раздел «MCP-токены»).

2. **JWT access-токен REST API** (`POST /api/v1/auth/login/`). Подходит для
   кратковременных сессий; время жизни по умолчанию — 1 час.

Если передан недействительный/отозванный токен, сервер отвечает
`401 Unauthorized` с заголовком `WWW-Authenticate: Bearer`.

## Инструменты (tools)

| Инструмент | Авторизация | Описание |
| :--- | :---: | :--- |
| `list_categories` | нет | Категории контента с количеством объектов |
| `list_genres` | нет | Жанры/стили; фильтр `query`, пагинация |
| `search_content` | нет | Поиск по каталогу: `query`, `category`, `genre`, `year`, `top_level`, `ordering`, `limit`, `offset` |
| `get_content` | нет | Детали элемента контента по `content_id`: описание, жанры, рейтинги, персоны, сезоны, метаданные |
| `get_content_children` | нет | Дочерние объекты (сезоны сериала) по `content_id` |
| `list_reviews` | нет | Отзывы с оценками 1–10; фильтры `content_id`, `group_id`, `user_id` |
| `list_groups` | нет / да для `my_groups_only` | Публичные группы и группы пользователя; `query`, `my_groups_only` |
| `get_group` | нет / да для приватных | Детали группы и участники по `group_id` |
| `get_group_content_comments` | да | Дерево обсуждения объекта в группе (только участники) |
| `get_my_profile` | да | Профиль текущего пользователя |
| `get_my_content` | да | «Мои объекты»; фильтры `status`, `category`, `genre` |
| `add_to_my_content` | да | Добавить/обновить объект в «Моих объектах»: `content_id`, `status`, `personal_rating` (1–10), `comment`, `is_public` |

Все инструменты возвращают результат в двух видах: `content` (текст с
JSON-представлением) и `structuredContent` (тот же объект в структурированном
виде). Ошибки выполнения инструмента возвращаются с `isError: true`; ошибки
валидации аргументов и неизвестный инструмент — JSON-RPC ошибка `-32602`.

## Ресурсы (resources)

- Шаблон `wt://content/{content_id}` — элемент контента в формате JSON.
- `resources/list` возвращает пустой список, `resources/templates/list` — шаблон
  выше, `resources/read` читает ресурс по URI.

## Примеры запросов

Инициализация:

```bash
curl -s https://wt.larimaritgroup.ru/mcp \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"curl","version":"1.0"}}}'
```

Уведомление о завершении инициализации (ответ `202 Accepted` без тела):

```bash
curl -s -o /dev/null -w "%{http_code}\n" https://wt.larimaritgroup.ru/mcp \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","method":"notifications/initialized"}'
```

Список инструментов:

```bash
curl -s https://wt.larimaritgroup.ru/mcp \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":2,"method":"tools/list"}'
```

Поиск контента:

```bash
curl -s https://wt.larimaritgroup.ru/mcp \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"search_content","arguments":{"query":"матрица","limit":5}}}'
```

Инструмент с авторизацией:

```bash
curl -s https://wt.larimaritgroup.ru/mcp \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -H "Authorization: Bearer wtmcp_..." \
  -d '{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"get_my_content","arguments":{"status":"watching"}}}'
```

## Подключение AI-клиентов

### Удалённые клиенты (HTTP + заголовок)

Если клиент поддерживает Streamable HTTP MCP и пользовательские заголовки,
укажите:

- URL: `https://wt.larimaritgroup.ru/mcp`
- Header: `Authorization: Bearer wtmcp_...` (если нужны личные инструменты)

Пример для Claude Code:

```bash
claude mcp add --transport http watching-together https://wt.larimaritgroup.ru/mcp \
  --header "Authorization: Bearer wtmcp_..."
```

### Локальные stdio-клиенты (Claude Desktop, Cursor и др.)

Для клиентов, поддерживающих только stdio-транспорт, в репозитории есть
прокси `scripts/mcp_stdio_proxy.py`, который пересылает JSON-RPC из stdin на
удалённый `/mcp`.

```json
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
```

Прокси использует только `requests` (уже есть в зависимостях проекта).

## Безопасность

- **Origin**: запросы с заголовком `Origin` проверяются; разрешены домены из
  `ALLOWED_HOSTS`, `CORS_ALLOWED_ORIGINS`, same-origin и дополнительные из
  переменной окружения `MCP_ALLOWED_ORIGINS` (через запятую). Запросы без
  `Origin` (нативные MCP-клиенты, CLI) разрешены.
- **Токены**: MCP-токены хранятся в виде SHA-256 хеша, поддерживают деактивацию
  без удаления, сырой токен показывается один раз (через сессию) и не логируется;
  в профиле и админке виден только префикс и время последнего использования.
- **Права**: приватные группы и их обсуждения доступны только участникам;
  инструменты `get_my_*`/`add_to_my_content` работают только с данными
  владельца токена.
- **CSRF**: MCP-эндпоинт не использует cookie-сессии, запросы аутентифицируются
  только Bearer-токеном.

## Развёртывание

Новых Python-зависимостей нет. После обновления кода на сервере:

```bash
python manage.py migrate
touch tmp/restart.txt
```

и при необходимости создать токен:

```bash
python manage.py create_mcp_token <username> --name "AI assistant"
```

## Тесты

```bash
python manage.py test apps.mcp apps.core
```
