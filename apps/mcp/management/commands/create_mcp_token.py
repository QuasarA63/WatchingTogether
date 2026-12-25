from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from apps.mcp.models import MCPToken


class Command(BaseCommand):
    help = 'Создать персональный MCP-токен для пользователя'

    def add_arguments(self, parser):
        parser.add_argument('username', help='Имя пользователя, которому принадлежит токен')
        parser.add_argument(
            '--name',
            default='',
            help='Название токена (например, «Claude Desktop»)',
        )

    def handle(self, *args, **options):
        User = get_user_model()
        username = options['username']
        try:
            user = User.objects.get(username=username)
        except User.DoesNotExist:
            raise CommandError(f'Пользователь «{username}» не найден.')

        token, raw_token = MCPToken.generate(user=user, name=options['name'])

        self.stdout.write(self.style.SUCCESS(f'MCP-токен создан (ID: {token.id}, префикс: {token.prefix}).'))
        self.stdout.write('')
        self.stdout.write('Сохраните токен — он больше не будет показан:')
        self.stdout.write(self.style.WARNING(raw_token))
        self.stdout.write('')
        self.stdout.write(
            'Передавайте его в заголовке: Authorization: Bearer <токен>'
        )
