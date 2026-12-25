from django.test import TestCase
from django.urls import reverse

from apps.mcp.models import MCPToken
from apps.users.models import User


class MCPTokenProfileTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='tester', password='secret123')
        self.other = User.objects.create_user(username='other', password='secret123')
        self.client.force_login(self.user)

    def test_profile_requires_login_for_token_actions(self):
        self.client.logout()
        response = self.client.post(reverse('mcp_token_create'), {'name': 'VoiceNotes'})
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse('login'), response.url)
        self.assertEqual(MCPToken.objects.count(), 0)

    def test_create_token_shows_raw_token_once(self):
        response = self.client.post(reverse('mcp_token_create'), {'name': 'VoiceNotes'})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse('profile'))

        token = MCPToken.objects.get(user=self.user, name='VoiceNotes')
        self.assertTrue(token.prefix.startswith(MCPToken.TOKEN_PREFIX))
        raw_token = self.client.session.get('mcp_new_token')
        self.assertTrue(raw_token and raw_token.startswith(MCPToken.TOKEN_PREFIX))
        self.assertEqual(token.key_hash, MCPToken.hash_token(raw_token))
        self.assertNotEqual(token.key_hash, raw_token)

        # Сырой токен не хранится в БД ни в одном поле
        for field in token._meta.fields:
            self.assertNotIn(raw_token, str(getattr(token, field.name)))

        response = self.client.get(reverse('profile'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, raw_token)
        self.assertContains(response, 'VoiceNotes')
        self.assertContains(response, 'https://wt.larimaritgroup.ru/mcp')

        # Повторный показ страницы не показывает токен снова
        response = self.client.get(reverse('profile'))
        self.assertNotContains(response, raw_token)
        self.assertContains(response, token.prefix)

    def test_create_token_validation(self):
        response = self.client.post(reverse('mcp_token_create'), {'name': '   '})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(MCPToken.objects.count(), 0)

        response = self.client.post(reverse('mcp_token_create'), {'name': 'x' * 101})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(MCPToken.objects.count(), 0)

    def test_create_token_limit(self):
        for index in range(MCPToken.MAX_ACTIVE_PER_USER):
            MCPToken.generate(self.user, name=f'token-{index}')

        response = self.client.post(reverse('mcp_token_create'), {'name': 'extra'})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            MCPToken.objects.filter(user=self.user, is_active=True).count(),
            MCPToken.MAX_ACTIVE_PER_USER,
        )
        self.assertFalse(MCPToken.objects.filter(name='extra').exists())

        # Отключение одного токена освобождает место для нового
        token = MCPToken.objects.filter(user=self.user, is_active=True).first()
        self.client.post(reverse('mcp_token_deactivate', args=[token.pk]))
        response = self.client.post(reverse('mcp_token_create'), {'name': 'extra'})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(MCPToken.objects.filter(user=self.user, name='extra').exists())

    def test_deactivate_own_token_only(self):
        own_token = MCPToken.generate(self.user, name='mine')[0]
        other_token = MCPToken.generate(self.other, name='other')[0]

        response = self.client.post(reverse('mcp_token_deactivate', args=[other_token.pk]))
        self.assertEqual(response.status_code, 404)
        other_token.refresh_from_db()
        self.assertTrue(other_token.is_active)

        response = self.client.get(reverse('profile'))
        self.assertNotContains(response, 'other')
        self.assertContains(response, 'mine')

        response = self.client.post(reverse('mcp_token_deactivate', args=[own_token.pk]))
        self.assertEqual(response.status_code, 302)
        own_token.refresh_from_db()
        self.assertFalse(own_token.is_active)
        self.assertTrue(MCPToken.objects.filter(pk=own_token.pk).exists())

    def test_profile_shows_last_used_and_status(self):
        token = MCPToken.generate(self.user, name='Claude Desktop')[0]
        response = self.client.get(reverse('profile'))
        self.assertContains(response, 'Claude Desktop')
        self.assertContains(response, 'Не использовался')
        self.assertContains(response, 'Активен')
        self.assertContains(response, 'Отключить')

        token.is_active = False
        token.save(update_fields=['is_active'])
        response = self.client.get(reverse('profile'))
        self.assertContains(response, 'Отключён')
        self.assertNotContains(response, 'Отключить')
