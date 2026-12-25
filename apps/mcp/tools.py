"""
Инструменты (tools) MCP-сервера «Смотрим вместе».

Каждый инструмент описан JSON Schema (inputSchema) и возвращает словарь,
который сериализуется в JSON и отдаётся клиенту как текстовый content и
structuredContent.
"""

import json
import logging
from dataclasses import dataclass
from typing import Callable

from django.db.models import Q

from apps.content.models import Category, ContentItem, Genre, UserContentItem
from apps.content.serializers import CategorySerializer, GenreSerializer
from apps.groups.models import Group, GroupContentComment, GroupMembership
from apps.groups.serializers import GroupContentCommentSerializer, GroupSerializer
from apps.reviews.models import Review
from apps.reviews.serializers import ReviewSerializer
from apps.users.serializers import UserSerializer

logger = logging.getLogger(__name__)

MAX_LIMIT = 100


class ToolError(Exception):
    """Ошибка выполнения инструмента (возвращается как isError=true)."""


class InvalidParamsError(Exception):
    """Ошибка валидации параметров (JSON-RPC -32602)."""


class ToolContext:
    """Контекст выполнения инструмента."""

    def __init__(self, request, user):
        self.request = request
        self.user = user

    @property
    def is_authenticated(self):
        return bool(self.user is not None and self.user.is_authenticated)


# ---------------------------------------------------------------------------
# Валидация аргументов по JSON Schema
# ---------------------------------------------------------------------------

def _matches_type(value, json_type):
    if json_type == 'string':
        return isinstance(value, str)
    if json_type == 'integer':
        return isinstance(value, int) and not isinstance(value, bool)
    if json_type == 'number':
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if json_type == 'boolean':
        return isinstance(value, bool)
    if json_type == 'array':
        return isinstance(value, list)
    if json_type == 'object':
        return isinstance(value, dict)
    if json_type == 'null':
        return value is None
    return True


def _validate_arguments(arguments, schema):
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        raise InvalidParamsError('Параметр arguments должен быть объектом.')

    properties = schema.get('properties', {})
    required = schema.get('required', [])

    for key in required:
        if key not in arguments or arguments[key] is None:
            raise InvalidParamsError(f'Не передан обязательный параметр «{key}».')

    for key, value in arguments.items():
        if key not in properties:
            if schema.get('additionalProperties') is False:
                raise InvalidParamsError(f'Неизвестный параметр «{key}».')
            continue

        spec = properties[key]
        expected_types = spec.get('type')
        if expected_types is not None:
            if isinstance(expected_types, str):
                expected_types = [expected_types]
            if not any(_matches_type(value, t) for t in expected_types):
                expected_label = ' или '.join(expected_types)
                raise InvalidParamsError(
                    f'Параметр «{key}» должен иметь тип {expected_label}.'
                )

        if 'enum' in spec and value not in spec['enum']:
            allowed = ', '.join(str(v) for v in spec['enum'])
            raise InvalidParamsError(
                f'Параметр «{key}» должен быть одним из: {allowed}.'
            )

        if isinstance(value, str):
            if 'minLength' in spec and len(value) < spec['minLength']:
                raise InvalidParamsError(
                    f'Параметр «{key}» слишком короткий (минимум {spec["minLength"]} символов).'
                )
            if 'maxLength' in spec and len(value) > spec['maxLength']:
                raise InvalidParamsError(
                    f'Параметр «{key}» слишком длинный (максимум {spec["maxLength"]} символов).'
                )

        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if 'minimum' in spec and value < spec['minimum']:
                raise InvalidParamsError(
                    f'Параметр «{key}» должен быть не меньше {spec["minimum"]}.'
                )
            if 'maximum' in spec and value > spec['maximum']:
                raise InvalidParamsError(
                    f'Параметр «{key}» должен быть не больше {spec["maximum"]}.'
                )

    return arguments


# ---------------------------------------------------------------------------
# Вспомогательные функции сериализации
# ---------------------------------------------------------------------------

def _iso(value):
    return value.isoformat() if value else None


def _file_url(request, field):
    if not field:
        return None
    try:
        return request.build_absolute_uri(field.url)
    except (ValueError, AttributeError):
        return None


def _reviews_count(item):
    prefetched = getattr(item, '_prefetched_objects_cache', {})
    if 'reviews' in prefetched:
        return len(prefetched['reviews'])
    return item.reviews.count()


def _content_summary(item, request):
    return {
        'id': item.id,
        'title': item.title,
        'original_title': item.original_title,
        'year': item.year,
        'category': {
            'id': item.category_id,
            'name': item.category.name,
            'slug': item.category.slug,
        },
        'genres': [
            {'id': genre.id, 'name': genre.name, 'slug': genre.slug}
            for genre in item.genres.all()
        ],
        'description': item.description,
        'poster_url': _file_url(request, item.poster),
        'external_rating': (
            float(item.external_rating) if item.external_rating is not None else None
        ),
        'average_rating': item.average_rating,
        'reviews_count': _reviews_count(item),
        'is_season': item.is_season,
        'season_number': item.season_number,
    }


def _content_detail(item, request):
    data = _content_summary(item, request)
    children = [
        child for child in item.children.all()
        if child.is_active
    ]
    children.sort(key=lambda c: (
        c.season_number if c.season_number is not None else 10 ** 6,
        c.year or 0,
        c.id,
    ))
    data.update({
        'external_id': item.external_id,
        'metadata': item.metadata,
        'is_ended': item.is_ended,
        'parent': (
            {'id': item.parent_id, 'title': item.parent.title}
            if item.parent_id else None
        ),
        'children': [_content_summary(child, request) for child in children],
        'persons': [
            {
                'id': link.person_id,
                'name': link.person.name,
                'role': link.role,
                'role_display': link.get_role_display(),
                'photo': link.person.photo or None,
            }
            for link in item.persons.all()
        ],
        'created_at': _iso(item.created_at),
        'updated_at': _iso(item.updated_at),
    })
    return data


def _user_content_entry(entry, request):
    return {
        'id': entry.id,
        'content': _content_summary(entry.content_item, request),
        'status': entry.status,
        'status_display': entry.get_status_display(),
        'personal_rating': entry.personal_rating,
        'comment': entry.comment,
        'is_public': entry.is_public,
        'created_at': _iso(entry.created_at),
        'updated_at': _iso(entry.updated_at),
    }


def _paginate(qs, limit, offset):
    total = qs.count()
    return total, list(qs[offset:offset + limit])


def _require_auth(ctx):
    if not ctx.is_authenticated:
        raise ToolError(
            'Требуется авторизация: передайте заголовок '
            'Authorization: Bearer <MCP-токен или JWT>.'
        )


# ---------------------------------------------------------------------------
# Реализация инструментов
# ---------------------------------------------------------------------------

def tool_list_categories(ctx, args):
    categories = Category.objects.all()
    data = CategorySerializer(
        categories, many=True, context={'request': ctx.request}
    ).data
    return {'count': len(data), 'categories': list(data)}


def tool_list_genres(ctx, args):
    qs = Genre.objects.all()
    query = (args.get('query') or '').strip()
    if query:
        qs = qs.filter(Q(name__icontains=query) | Q(slug__icontains=query))
    limit = args.get('limit', 100)
    offset = args.get('offset', 0)
    total, genres = _paginate(qs, limit, offset)
    data = GenreSerializer(
        genres, many=True, context={'request': ctx.request}
    ).data
    return {
        'count': total,
        'limit': limit,
        'offset': offset,
        'genres': list(data),
    }


CONTENT_ORDERINGS = [
    'title', '-title', 'year', '-year', '-created_at',
    'external_rating', '-external_rating',
]


def tool_search_content(ctx, args):
    qs = (
        ContentItem.objects
        .filter(is_active=True)
        .select_related('category', 'parent')
        .prefetch_related('genres', 'reviews')
    )

    query = (args.get('query') or '').strip()
    if query:
        qs = qs.filter(
            Q(title__icontains=query)
            | Q(original_title__icontains=query)
            | Q(description__icontains=query)
        )

    category = (args.get('category') or '').strip()
    if category:
        qs = qs.filter(category__slug=category)

    genre = (args.get('genre') or '').strip()
    if genre:
        qs = qs.filter(genres__slug=genre)

    year = args.get('year')
    if year is not None:
        qs = qs.filter(year=year)

    if args.get('top_level', True):
        qs = qs.filter(parent__isnull=True)

    ordering = args.get('ordering', '-created_at')
    qs = qs.order_by(ordering, 'id').distinct()

    limit = args.get('limit', 20)
    offset = args.get('offset', 0)
    total, items = _paginate(qs, limit, offset)
    return {
        'count': total,
        'limit': limit,
        'offset': offset,
        'items': [_content_summary(item, ctx.request) for item in items],
    }


def _get_content_queryset():
    return (
        ContentItem.objects
        .filter(is_active=True)
        .select_related('category', 'parent')
        .prefetch_related(
            'genres',
            'reviews',
            'persons__person',
            'children__category',
            'children__genres',
            'children__reviews',
        )
    )


def get_content_resource(ctx, content_id):
    """Вернуть детали контента для MCP-ресурса wt://content/{id} (или None)."""
    item = _get_content_queryset().filter(pk=content_id).first()
    if item is None:
        return None
    return _content_detail(item, ctx.request)


def tool_get_content(ctx, args):
    item = _get_content_queryset().filter(pk=args['content_id']).first()
    if item is None:
        raise ToolError(f'Элемент контента с ID {args["content_id"]} не найден.')
    return {'content': _content_detail(item, ctx.request)}


def tool_get_content_children(ctx, args):
    parent = (
        ContentItem.objects
        .filter(is_active=True, pk=args['content_id'])
        .first()
    )
    if parent is None:
        raise ToolError(f'Элемент контента с ID {args["content_id"]} не найден.')

    qs = (
        parent.children
        .filter(is_active=True)
        .select_related('category', 'parent')
        .prefetch_related('genres', 'reviews')
    )
    limit = args.get('limit', 50)
    offset = args.get('offset', 0)
    all_children = list(qs)
    all_children.sort(key=lambda c: (
        c.season_number if c.season_number is not None else 10 ** 6,
        c.year or 0,
        c.id,
    ))
    total = len(all_children)
    children = all_children[offset:offset + limit]
    return {
        'parent': {'id': parent.id, 'title': parent.title},
        'count': total,
        'limit': limit,
        'offset': offset,
        'items': [_content_summary(child, ctx.request) for child in children],
    }


def tool_list_reviews(ctx, args):
    qs = Review.objects.select_related('user', 'content_item', 'group').prefetch_related('comments')
    if args.get('content_id') is not None:
        qs = qs.filter(content_item_id=args['content_id'])
    if args.get('group_id') is not None:
        qs = qs.filter(group_id=args['group_id'])
    if args.get('user_id') is not None:
        qs = qs.filter(user_id=args['user_id'])
    qs = qs.order_by('-created_at', '-id')

    limit = args.get('limit', 20)
    offset = args.get('offset', 0)
    total, reviews = _paginate(qs, limit, offset)
    data = ReviewSerializer(
        reviews, many=True, context={'request': ctx.request}
    ).data
    return {
        'count': total,
        'limit': limit,
        'offset': offset,
        'items': list(data),
    }


def tool_list_groups(ctx, args):
    qs = Group.objects.select_related('owner')
    my_groups_only = args.get('my_groups_only', False)

    if my_groups_only:
        _require_auth(ctx)
        qs = qs.filter(Q(owner=ctx.user) | Q(members=ctx.user)).distinct()
    elif ctx.is_authenticated:
        qs = qs.filter(
            Q(is_private=False) | Q(owner=ctx.user) | Q(members=ctx.user)
        ).distinct()
    else:
        qs = qs.filter(is_private=False)

    query = (args.get('query') or '').strip()
    if query:
        qs = qs.filter(Q(name__icontains=query) | Q(description__icontains=query))

    qs = qs.order_by('-created_at', '-id')
    limit = args.get('limit', 20)
    offset = args.get('offset', 0)
    total, groups = _paginate(qs, limit, offset)
    data = GroupSerializer(
        groups, many=True, context={'request': ctx.request}
    ).data
    return {
        'count': total,
        'limit': limit,
        'offset': offset,
        'items': list(data),
    }


def tool_get_group(ctx, args):
    group = Group.objects.select_related('owner').filter(pk=args['group_id']).first()
    if group is None:
        raise ToolError(f'Группа с ID {args["group_id"]} не найдена.')

    membership = None
    if ctx.is_authenticated:
        membership = GroupMembership.objects.filter(
            group=group, user=ctx.user
        ).first()

    if group.is_private and group.owner_id != getattr(ctx.user, 'id', None) and not membership:
        raise ToolError('Это приватная группа; доступ есть только у участников.')

    data = GroupSerializer(group, context={'request': ctx.request}).data
    memberships = (
        GroupMembership.objects
        .filter(group=group)
        .select_related('user')
        .order_by('role', 'user__username')
    )
    members = [
        {
            'user_id': m.user_id,
            'username': m.user.username,
            'role': m.role,
            'role_display': m.get_role_display(),
        }
        for m in memberships[:500]
    ]
    return {
        'group': data,
        'members': members,
        'viewer_is_member': membership is not None,
    }


def tool_get_group_content_comments(ctx, args):
    _require_auth(ctx)
    group = Group.objects.filter(pk=args['group_id']).first()
    if group is None:
        raise ToolError(f'Группа с ID {args["group_id"]} не найдена.')

    if not GroupMembership.objects.filter(group=group, user=ctx.user).exists():
        raise ToolError('Обсуждения доступны только участникам группы.')

    content_item = ContentItem.objects.filter(pk=args['content_id']).first()
    if content_item is None:
        raise ToolError(f'Элемент контента с ID {args["content_id"]} не найден.')

    qs = (
        GroupContentComment.objects
        .filter(group=group, content_item=content_item, parent=None)
        .select_related('user')
        .prefetch_related('replies__user')
        .order_by('created_at', 'id')
    )
    limit = args.get('limit', 50)
    offset = args.get('offset', 0)
    total, comments = _paginate(qs, limit, offset)
    data = GroupContentCommentSerializer(
        comments, many=True, context={'request': ctx.request}
    ).data
    return {
        'group': {'id': group.id, 'name': group.name},
        'content': {'id': content_item.id, 'title': content_item.title},
        'count': total,
        'limit': limit,
        'offset': offset,
        'items': list(data),
    }


def tool_get_my_profile(ctx, args):
    _require_auth(ctx)
    data = UserSerializer(ctx.user, context={'request': ctx.request}).data
    return {'profile': data}


def tool_get_my_content(ctx, args):
    _require_auth(ctx)
    qs = (
        UserContentItem.objects
        .filter(user=ctx.user, content_item__is_active=True)
        .select_related('content_item', 'content_item__category')
        .prefetch_related('content_item__genres', 'content_item__reviews')
    )
    status_filter = args.get('status')
    if status_filter:
        qs = qs.filter(status=status_filter)
    category = (args.get('category') or '').strip()
    if category:
        qs = qs.filter(content_item__category__slug=category)
    genre = (args.get('genre') or '').strip()
    if genre:
        qs = qs.filter(content_item__genres__slug=genre)

    qs = qs.order_by('-created_at', '-id').distinct()
    limit = args.get('limit', 20)
    offset = args.get('offset', 0)
    total, entries = _paginate(qs, limit, offset)
    return {
        'count': total,
        'limit': limit,
        'offset': offset,
        'items': [_user_content_entry(entry, ctx.request) for entry in entries],
    }


def tool_add_to_my_content(ctx, args):
    _require_auth(ctx)
    item = (
        ContentItem.objects
        .filter(is_active=True, parent__isnull=True, pk=args['content_id'])
        .first()
    )
    if item is None:
        raise ToolError(
            f'Активный элемент контента с ID {args["content_id"]} не найден.'
        )

    entry = UserContentItem.objects.filter(user=ctx.user, content_item=item).first()
    created = False
    if entry is None:
        entry = UserContentItem(
            user=ctx.user,
            content_item=item,
            status=args.get('status', UserContentItem.Status.PLANNED),
            comment=args.get('comment', ''),
            personal_rating=args.get('personal_rating'),
            is_public=args.get('is_public', False),
        )
        created = True
    else:
        if 'status' in args:
            entry.status = args['status']
        if 'comment' in args:
            entry.comment = args['comment']
        if 'personal_rating' in args:
            entry.personal_rating = args['personal_rating']
        if 'is_public' in args:
            entry.is_public = args['is_public']

    entry.save()
    return {
        'created': created,
        'item': _user_content_entry(entry, ctx.request),
    }


# ---------------------------------------------------------------------------
# Реестр инструментов
# ---------------------------------------------------------------------------

@dataclass
class ToolSpec:
    name: str
    title: str
    description: str
    input_schema: dict
    handler: Callable
    read_only: bool = True
    idempotent: bool = True
    requires_auth: bool = False

    def to_definition(self):
        return {
            'name': self.name,
            'title': self.title,
            'description': self.description,
            'inputSchema': self.input_schema,
            'annotations': {
                'title': self.title,
                'readOnlyHint': self.read_only,
                'destructiveHint': False,
                'idempotentHint': self.idempotent,
                'openWorldHint': False,
            },
        }


def _schema(properties=None, required=None):
    schema = {
        'type': 'object',
        'properties': properties or {},
        'additionalProperties': False,
    }
    if required:
        schema['required'] = required
    return schema


_LIMIT_PROP = {
    'type': 'integer',
    'minimum': 1,
    'maximum': MAX_LIMIT,
    'description': 'Максимальное количество элементов в ответе',
}
_OFFSET_PROP = {
    'type': 'integer',
    'minimum': 0,
    'description': 'Смещение для постраничной выдачи',
}

_STATUS_ENUM = ['planned', 'watching', 'on_hold', 'completed']

TOOLS = [
    ToolSpec(
        name='list_categories',
        title='Список категорий контента',
        description='Возвращает категории контента проекта (фильмы, сериалы, музыка и т.д.) с количеством объектов.',
        input_schema=_schema(),
        handler=tool_list_categories,
    ),
    ToolSpec(
        name='list_genres',
        title='Список жанров',
        description='Возвращает жанры/стили контента с количеством объектов. Можно отфильтровать по подстроке query.',
        input_schema=_schema({
            'query': {
                'type': 'string',
                'maxLength': 100,
                'description': 'Поиск по названию или slug жанра',
            },
            'limit': _LIMIT_PROP,
            'offset': _OFFSET_PROP,
        }),
        handler=tool_list_genres,
    ),
    ToolSpec(
        name='search_content',
        title='Поиск контента',
        description=(
            'Поиск объектов каталога по названию/описанию с фильтрами по категории, жанру и году. '
            'По умолчанию возвращает только родительские объекты (без сезонов); '
            'укажите top_level=false, чтобы искать и сезоны.'
        ),
        input_schema=_schema({
            'query': {
                'type': 'string',
                'maxLength': 255,
                'description': 'Строка поиска по названию, оригинальному названию и описанию',
            },
            'category': {
                'type': 'string',
                'maxLength': 100,
                'description': 'Slug категории (например, movies, series, music)',
            },
            'genre': {
                'type': 'string',
                'maxLength': 100,
                'description': 'Slug жанра',
            },
            'year': {
                'type': 'integer',
                'minimum': 1800,
                'maximum': 2200,
                'description': 'Год выпуска',
            },
            'top_level': {
                'type': 'boolean',
                'description': 'Только родительские объекты (по умолчанию true)',
            },
            'ordering': {
                'type': 'string',
                'enum': CONTENT_ORDERINGS,
                'description': 'Сортировка (по умолчанию -created_at)',
            },
            'limit': _LIMIT_PROP,
            'offset': _OFFSET_PROP,
        }),
        handler=tool_search_content,
    ),
    ToolSpec(
        name='get_content',
        title='Детали элемента контента',
        description=(
            'Возвращает подробную информацию об элементе контента по ID: описание, жанры, '
            'рейтинги, персоны, родителя, дочерние объекты (сезоны) и метаданные.'
        ),
        input_schema=_schema({
            'content_id': {
                'type': 'integer',
                'minimum': 1,
                'description': 'ID элемента контента',
            },
        }, required=['content_id']),
        handler=tool_get_content,
    ),
    ToolSpec(
        name='get_content_children',
        title='Дочерние объекты контента',
        description='Возвращает дочерние объекты элемента контента (например, сезоны сериала).',
        input_schema=_schema({
            'content_id': {
                'type': 'integer',
                'minimum': 1,
                'description': 'ID родительского элемента контента',
            },
            'limit': _LIMIT_PROP,
            'offset': _OFFSET_PROP,
        }, required=['content_id']),
        handler=tool_get_content_children,
    ),
    ToolSpec(
        name='list_reviews',
        title='Список отзывов',
        description=(
            'Возвращает отзывы пользователей с оценками (1-10). '
            'Можно фильтровать по content_id, group_id и user_id.'
        ),
        input_schema=_schema({
            'content_id': {
                'type': 'integer',
                'minimum': 1,
                'description': 'ID элемента контента',
            },
            'group_id': {
                'type': 'integer',
                'minimum': 1,
                'description': 'ID группы',
            },
            'user_id': {
                'type': 'integer',
                'minimum': 1,
                'description': 'ID пользователя',
            },
            'limit': _LIMIT_PROP,
            'offset': _OFFSET_PROP,
        }),
        handler=tool_list_reviews,
    ),
    ToolSpec(
        name='list_groups',
        title='Список групп',
        description=(
            'Возвращает публичные группы и (для авторизованных) приватные группы пользователя. '
            'my_groups_only=true вернёт только группы, где пользователь — участник или владелец.'
        ),
        input_schema=_schema({
            'query': {
                'type': 'string',
                'maxLength': 255,
                'description': 'Поиск по названию или описанию группы',
            },
            'my_groups_only': {
                'type': 'boolean',
                'description': 'Только группы текущего пользователя (требуется авторизация)',
            },
            'limit': _LIMIT_PROP,
            'offset': _OFFSET_PROP,
        }),
        handler=tool_list_groups,
    ),
    ToolSpec(
        name='get_group',
        title='Детали группы',
        description='Возвращает информацию о группе и список её участников. Приватная группа доступна только участникам.',
        input_schema=_schema({
            'group_id': {
                'type': 'integer',
                'minimum': 1,
                'description': 'ID группы',
            },
        }, required=['group_id']),
        handler=tool_get_group,
    ),
    ToolSpec(
        name='get_group_content_comments',
        title='Обсуждение объекта в группе',
        description=(
            'Возвращает дерево комментариев к обсуждению элемента контента внутри группы. '
            'Доступно только участникам группы (требуется авторизация).'
        ),
        input_schema=_schema({
            'group_id': {
                'type': 'integer',
                'minimum': 1,
                'description': 'ID группы',
            },
            'content_id': {
                'type': 'integer',
                'minimum': 1,
                'description': 'ID элемента контента',
            },
            'limit': _LIMIT_PROP,
            'offset': _OFFSET_PROP,
        }, required=['group_id', 'content_id']),
        handler=tool_get_group_content_comments,
        requires_auth=True,
    ),
    ToolSpec(
        name='get_my_profile',
        title='Мой профиль',
        description='Возвращает профиль текущего пользователя (требуется авторизация).',
        input_schema=_schema(),
        handler=tool_get_my_profile,
        requires_auth=True,
    ),
    ToolSpec(
        name='get_my_content',
        title='Мои объекты',
        description=(
            'Возвращает список «Моих объектов» текущего пользователя со статусами просмотра, '
            'личными оценками и комментариями. Можно фильтровать по статусу, категории и жанру.'
        ),
        input_schema=_schema({
            'status': {
                'type': 'string',
                'enum': _STATUS_ENUM,
                'description': 'Статус просмотра: planned, watching, on_hold, completed',
            },
            'category': {
                'type': 'string',
                'maxLength': 100,
                'description': 'Slug категории',
            },
            'genre': {
                'type': 'string',
                'maxLength': 100,
                'description': 'Slug жанра',
            },
            'limit': _LIMIT_PROP,
            'offset': _OFFSET_PROP,
        }),
        handler=tool_get_my_content,
        requires_auth=True,
    ),
    ToolSpec(
        name='add_to_my_content',
        title='Добавить/обновить объект в «Моих объектах»',
        description=(
            'Добавляет элемент контента в «Мои объекты» текущего пользователя или обновляет '
            'существующую запись (статус, оценку 1-10, комментарий, публичность). '
            'Требуется авторизация.'
        ),
        input_schema=_schema({
            'content_id': {
                'type': 'integer',
                'minimum': 1,
                'description': 'ID элемента контента',
            },
            'status': {
                'type': 'string',
                'enum': _STATUS_ENUM,
                'description': 'Статус просмотра',
            },
            'personal_rating': {
                'type': ['integer', 'null'],
                'minimum': 1,
                'maximum': 10,
                'description': 'Личная оценка от 1 до 10 (null — сбросить)',
            },
            'comment': {
                'type': 'string',
                'maxLength': 5000,
                'description': 'Личный комментарий',
            },
            'is_public': {
                'type': 'boolean',
                'description': 'Показывать комментарий публично на главной',
            },
        }, required=['content_id']),
        handler=tool_add_to_my_content,
        read_only=False,
        idempotent=True,
        requires_auth=True,
    ),
]

TOOLS_BY_NAME = {tool.name: tool for tool in TOOLS}


def list_tool_definitions():
    return [tool.to_definition() for tool in TOOLS]


def _success_result(result):
    return {
        'content': [
            {
                'type': 'text',
                'text': json.dumps(result, ensure_ascii=False, indent=2, default=str),
            }
        ],
        'structuredContent': result if isinstance(result, dict) else {'result': result},
        'isError': False,
    }


def _error_result(message):
    return {
        'content': [{'type': 'text', 'text': message}],
        'isError': True,
    }


def execute_tool(name, arguments, ctx):
    """
    Выполнить инструмент по имени.

    Ошибки протокола/валидации выбрасывают InvalidParamsError.
    Ошибки выполнения возвращаются как результат с isError=true.
    """
    if not isinstance(name, str) or not name:
        raise InvalidParamsError('Не передан параметр name инструмента.')

    spec = TOOLS_BY_NAME.get(name)
    if spec is None:
        raise InvalidParamsError(f'Неизвестный инструмент: {name}')

    arguments = _validate_arguments(arguments, spec.input_schema)

    if spec.requires_auth and not ctx.is_authenticated:
        return _error_result(
            'Требуется авторизация: передайте заголовок '
            'Authorization: Bearer <MCP-токен или JWT>.'
        )

    try:
        result = spec.handler(ctx, arguments)
    except ToolError as exc:
        logger.debug('MCP tool %s returned domain error: %s', name, exc)
        return _error_result(str(exc))
    except Exception:
        logger.exception('MCP tool %s failed', name)
        return _error_result('Внутренняя ошибка при выполнении инструмента.')

    return _success_result(result)
