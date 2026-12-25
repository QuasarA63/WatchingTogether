import json
from io import StringIO

from django.core.management import call_command
from django.test import TestCase
from rest_framework_simplejwt.tokens import RefreshToken

from apps.content.models import Category, ContentItem, Genre, UserContentItem
from apps.groups.models import Group, GroupContentComment, GroupMembership
from apps.mcp.models import MCPToken
from apps.reviews.models import Review
from apps.users.models import User


class MCPEndpointTests(TestCase):
    url = '/mcp'

    def setUp(self):
        self.user = User.objects.create_user(username='tester', password='secret123')
        self.category = Category.objects.create(name='Фильмы', slug='movies')
        self.genre = Genre.objects.create(name='Драма', slug='drama')
        self.content = ContentItem.objects.create(
            category=self.category,
            title='Тестовый фильм',
            original_title='Test Movie',
            description='Описание тестового фильма',
            year=2020,
        )
        self.content.genres.add(self.genre)

    # -- helpers ---------------------------------------------------------

    def post_raw(self, payload, **extra):
        data = payload if isinstance(payload, str) else json.dumps(payload)
        return self.client.post(
            self.url,
            data=data,
            content_type='application/json',
            HTTP_ACCEPT='application/json, text/event-stream',
            **extra,
        )

    def rpc(self, method, params=None, request_id=1, **extra):
        payload = {'jsonrpc': '2.0', 'method': method}
        if params is not None:
            payload['params'] = params
        if request_id is not None:
            payload['id'] = request_id
        response = self.post_raw(payload, **extra)
        body = json.loads(response.content.decode('utf-8')) if response.content else None
        return response, body

    def call_tool(self, name, arguments=None, **extra):
        _response, body = self.rpc(
            'tools/call',
            {'name': name, 'arguments': arguments or {}},
            **extra,
        )
        return body['result']

    def auth_headers(self):
        token, raw = MCPToken.generate(self.user, name='test')
        return {'HTTP_AUTHORIZATION': f'Bearer {raw}'}, token

    # -- protocol --------------------------------------------------------

    def test_initialize_handshake(self):
        response, body = self.rpc(
            'initialize',
            {
                'protocolVersion': '2025-03-26',
                'capabilities': {},
                'clientInfo': {'name': 'test-client', 'version': '1.0'},
            },
        )
        self.assertEqual(response.status_code, 200)
        result = body['result']
        self.assertEqual(result['protocolVersion'], '2025-03-26')
        self.assertIn('tools', result['capabilities'])
        self.assertEqual(result['serverInfo']['name'], 'watching-together')
        self.assertIn('instructions', result)

    def test_initialize_returns_latest_version_for_unknown(self):
        _response, body = self.rpc('initialize', {'protocolVersion': '1999-01-01'})
        self.assertEqual(body['result']['protocolVersion'], '2025-06-18')

    def test_notification_returns_202_without_body(self):
        response = self.post_raw({
            'jsonrpc': '2.0',
            'method': 'notifications/initialized',
        })
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.content, b'')

    def test_ping(self):
        _response, body = self.rpc('ping')
        self.assertEqual(body['result'], {})

    def test_tools_list(self):
        _response, body = self.rpc('tools/list')
        tools = body['result']['tools']
        names = {tool['name'] for tool in tools}
        self.assertTrue({
            'list_categories',
            'list_genres',
            'search_content',
            'get_content',
            'get_content_children',
            'list_reviews',
            'list_groups',
            'get_group',
            'get_my_profile',
            'get_my_content',
            'add_to_my_content',
        }.issubset(names))
        for tool in tools:
            self.assertIn('description', tool)
            self.assertEqual(tool['inputSchema']['type'], 'object')

    def test_invalid_json_returns_parse_error(self):
        response = self.post_raw('{bad json')
        self.assertEqual(response.status_code, 400)
        body = json.loads(response.content)
        self.assertEqual(body['error']['code'], -32700)

    def test_unknown_method_and_tool(self):
        _response, body = self.rpc('unknown/method')
        self.assertEqual(body['error']['code'], -32601)

        _response, body = self.rpc('tools/call', {'name': 'no_such_tool'})
        self.assertEqual(body['error']['code'], -32602)

    def test_comments_notification_batch_support(self):
        payload = [
            {'jsonrpc': '2.0', 'method': 'notifications/initialized'},
            {'jsonrpc': '2.0', 'id': 5, 'method': 'ping'},
        ]
        response = self.post_raw(payload)
        self.assertEqual(response.status_code, 200)
        body = json.loads(response.content)
        self.assertEqual(len(body), 1)
        self.assertEqual(body[0]['id'], 5)

    def test_get_not_allowed(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 405)
        self.assertEqual(response['Allow'], 'POST')

    def test_origin_validation(self):
        response, _ = self.rpc(
            'ping', HTTP_ORIGIN='https://evil.example'
        )
        self.assertEqual(response.status_code, 403)

        response, body = self.rpc('ping', HTTP_ORIGIN='https://testserver')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(body['result'], {})

    # -- public tools ----------------------------------------------------

    def test_list_categories_and_genres(self):
        result = self.call_tool('list_categories')
        self.assertFalse(result['isError'])
        self.assertEqual(result['structuredContent']['count'], 1)
        self.assertEqual(result['structuredContent']['categories'][0]['slug'], 'movies')

        result = self.call_tool('list_genres', {'query': 'Драм'})
        self.assertFalse(result['isError'])
        self.assertEqual(result['structuredContent']['count'], 1)

    def test_search_content(self):
        result = self.call_tool('search_content', {'query': 'Тестовый'})
        self.assertFalse(result['isError'])
        data = result['structuredContent']
        self.assertEqual(data['count'], 1)
        self.assertEqual(data['items'][0]['title'], 'Тестовый фильм')
        self.assertEqual(data['items'][0]['genres'][0]['slug'], 'drama')
        # Текстовая часть содержит тот же JSON
        text_data = json.loads(result['content'][0]['text'])
        self.assertEqual(text_data['count'], 1)

    def test_search_content_validation(self):
        _response, body = self.rpc(
            'tools/call',
            {'name': 'search_content', 'arguments': {'limit': 1000}},
        )
        self.assertEqual(body['error']['code'], -32602)

    def test_get_content_and_not_found(self):
        result = self.call_tool('get_content', {'content_id': self.content.id})
        self.assertFalse(result['isError'])
        content = result['structuredContent']['content']
        self.assertEqual(content['title'], 'Тестовый фильм')
        self.assertEqual(content['category']['slug'], 'movies')
        self.assertIsNone(content['parent'])

        result = self.call_tool('get_content', {'content_id': 999999})
        self.assertTrue(result['isError'])

    def test_get_content_children(self):
        season = ContentItem.objects.create(
            category=self.category,
            parent=self.content,
            title='Сезон 1',
            metadata={'season_number': 1},
        )
        result = self.call_tool('get_content_children', {'content_id': self.content.id})
        self.assertFalse(result['isError'])
        data = result['structuredContent']
        self.assertEqual(data['count'], 1)
        self.assertEqual(data['items'][0]['id'], season.id)
        self.assertTrue(data['items'][0]['is_season'])

    def test_list_reviews(self):
        Review.objects.create(
            user=self.user,
            content_item=self.content,
            rating=9,
            title='Отлично',
            text='Очень понравилось',
        )
        result = self.call_tool('list_reviews', {'content_id': self.content.id})
        self.assertFalse(result['isError'])
        data = result['structuredContent']
        self.assertEqual(data['count'], 1)
        self.assertEqual(data['items'][0]['rating'], 9)

    def test_groups_privacy_and_comments(self):
        group = Group.objects.create(
            name='Закрытая группа',
            owner=self.user,
            is_private=True,
        )
        GroupMembership.objects.create(group=group, user=self.user, role='owner')
        GroupContentComment.objects.create(
            group=group,
            content_item=self.content,
            user=self.user,
            text='Обсуждаем фильм',
        )

        result = self.call_tool('get_group', {'group_id': group.id})
        self.assertTrue(result['isError'])

        result = self.call_tool('list_groups')
        self.assertEqual(result['structuredContent']['count'], 0)

        headers, _token = self.auth_headers()
        result = self.call_tool('get_group', {'group_id': group.id}, **headers)
        self.assertFalse(result['isError'])
        self.assertEqual(result['structuredContent']['group']['name'], 'Закрытая группа')
        self.assertTrue(result['structuredContent']['viewer_is_member'])

        result = self.call_tool(
            'get_group_content_comments',
            {'group_id': group.id, 'content_id': self.content.id},
            **headers,
        )
        self.assertFalse(result['isError'])
        self.assertEqual(result['structuredContent']['count'], 1)
        self.assertEqual(
            result['structuredContent']['items'][0]['text'],
            'Обсуждаем фильм',
        )

    # -- resources -------------------------------------------------------

    def test_resources(self):
        _response, body = self.rpc('resources/templates/list')
        templates = body['result']['resourceTemplates']
        self.assertEqual(templates[0]['uriTemplate'], 'wt://content/{content_id}')

        uri = f'wt://content/{self.content.id}'
        _response, body = self.rpc('resources/read', {'uri': uri})
        contents = body['result']['contents']
        self.assertEqual(contents[0]['uri'], uri)
        data = json.loads(contents[0]['text'])
        self.assertEqual(data['title'], 'Тестовый фильм')

        _response, body = self.rpc('resources/read', {'uri': 'wt://content/999999'})
        self.assertEqual(body['error']['code'], -32002)

    # -- auth ------------------------------------------------------------

    def test_private_tool_requires_auth(self):
        result = self.call_tool('get_my_content')
        self.assertTrue(result['isError'])

        headers, _token = self.auth_headers()
        result = self.call_tool('get_my_content', **headers)
        self.assertFalse(result['isError'])
        self.assertEqual(result['structuredContent']['count'], 0)

        UserContentItem.objects.create(
            user=self.user,
            content_item=self.content,
            status=UserContentItem.Status.WATCHING,
            personal_rating=8,
        )
        result = self.call_tool('get_my_content', {'status': 'watching'}, **headers)
        self.assertEqual(result['structuredContent']['count'], 1)
        entry = result['structuredContent']['items'][0]
        self.assertEqual(entry['content']['title'], 'Тестовый фильм')
        self.assertEqual(entry['personal_rating'], 8)

    def test_mcp_token_storage_and_revocation(self):
        headers, token = self.auth_headers()
        self.assertTrue(token.prefix.startswith('wtmcp_'))
        self.assertNotEqual(token.key_hash, token.prefix)
        self.assertEqual(MCPToken.authenticate('invalid-token'), None)

        result = self.call_tool('get_my_profile', **headers)
        self.assertFalse(result['isError'])
        self.assertEqual(result['structuredContent']['profile']['username'], 'tester')
        token.refresh_from_db()
        self.assertIsNotNone(token.last_used_at)

        token.is_active = False
        token.save(update_fields=['is_active'])
        response, _body = self.rpc('tools/list', **headers)
        self.assertEqual(response.status_code, 401)
        self.assertIn('Bearer', response['WWW-Authenticate'])

    def test_jwt_auth(self):
        access = str(RefreshToken.for_user(self.user).access_token)
        response, body = self.rpc(
            'tools/call',
            {'name': 'get_my_profile', 'arguments': {}},
            HTTP_AUTHORIZATION=f'Bearer {access}',
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(body['result']['isError'])
        self.assertEqual(
            body['result']['structuredContent']['profile']['username'],
            'tester',
        )

    def test_invalid_auth_header_returns_401(self):
        response, body = self.rpc(
            'ping', HTTP_AUTHORIZATION='Bearer wtmcp_not-a-real-token'
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(body['error']['code'], -32001)

    def test_add_to_my_content(self):
        headers, _token = self.auth_headers()
        result = self.call_tool(
            'add_to_my_content',
            {
                'content_id': self.content.id,
                'status': 'watching',
                'personal_rating': 8,
                'comment': 'Смотрю',
            },
            **headers,
        )
        self.assertFalse(result['isError'])
        data = result['structuredContent']
        self.assertTrue(data['created'])
        self.assertEqual(data['item']['status'], 'watching')

        result = self.call_tool(
            'add_to_my_content',
            {'content_id': self.content.id, 'status': 'completed'},
            **headers,
        )
        data = result['structuredContent']
        self.assertFalse(data['created'])
        self.assertEqual(data['item']['status'], 'completed')
        # Непереданные поля сохранили прежние значения
        self.assertEqual(data['item']['personal_rating'], 8)
        self.assertEqual(data['item']['comment'], 'Смотрю')

        entry = UserContentItem.objects.get(user=self.user, content_item=self.content)
        self.assertEqual(entry.status, 'completed')

        _response, body = self.rpc(
            'tools/call',
            {
                'name': 'add_to_my_content',
                'arguments': {'content_id': self.content.id, 'personal_rating': 11},
            },
            **headers,
        )
        self.assertEqual(body['error']['code'], -32602)

    def test_create_mcp_token_command(self):
        out = StringIO()
        call_command('create_mcp_token', 'tester', '--name', 'cli-test', stdout=out)
        self.assertIn('wtmcp_', out.getvalue())
        self.assertTrue(MCPToken.objects.filter(user=self.user, name='cli-test').exists())
