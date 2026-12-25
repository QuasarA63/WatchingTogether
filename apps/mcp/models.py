import hashlib
import secrets

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.models import TimeStampedModel


class MCPToken(TimeStampedModel):
    """
    Персональный токен доступа к MCP-серверу.

    Используется внешними AI-моделями и MCP-клиентами вместо короткоживущего
    JWT access-токена. В базе хранится только SHA-256 хеш токена.
    """

    TOKEN_PREFIX = 'wtmcp_'
    PREFIX_DISPLAY_LENGTH = 12
    MAX_ACTIVE_PER_USER = 10

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='mcp_tokens',
        verbose_name=_('Пользователь')
    )
    name = models.CharField(
        max_length=100,
        blank=True,
        verbose_name=_('Название'),
        help_text=_('Например, «Claude Desktop» или «Cursor»')
    )
    prefix = models.CharField(
        max_length=16,
        editable=False,
        verbose_name=_('Префикс')
    )
    key_hash = models.CharField(
        max_length=64,
        unique=True,
        editable=False,
        verbose_name=_('Хеш токена')
    )
    is_active = models.BooleanField(
        default=True,
        verbose_name=_('Активен')
    )
    last_used_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name=_('Последнее использование')
    )

    class Meta:
        verbose_name = _('MCP-токен')
        verbose_name_plural = _('MCP-токены')
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.user.username} — {self.name or self.prefix}'

    @staticmethod
    def hash_token(raw_token):
        """Вернуть SHA-256 хеш токена в hex-формате."""
        return hashlib.sha256(raw_token.encode('utf-8')).hexdigest()

    @classmethod
    def generate(cls, user, name=''):
        """
        Создать новый токен для пользователя.

        Возвращает кортеж (token, raw_token). Сырой токен показывается
        пользователю только один раз — в базе остаётся лишь хеш.
        """
        raw_token = cls.TOKEN_PREFIX + secrets.token_urlsafe(32)
        token = cls.objects.create(
            user=user,
            name=name,
            prefix=raw_token[:cls.PREFIX_DISPLAY_LENGTH],
            key_hash=cls.hash_token(raw_token),
        )
        return token, raw_token

    @classmethod
    def authenticate(cls, raw_token):
        """
        Найти активного пользователя по сырому токену.

        Возвращает User или None. При успешной проверке обновляет last_used_at.
        """
        if not raw_token:
            return None
        token = (
            cls.objects
            .select_related('user')
            .filter(
                key_hash=cls.hash_token(raw_token),
                is_active=True,
                user__is_active=True,
            )
            .first()
        )
        if token is None:
            return None
        token.last_used_at = timezone.now()
        token.save(update_fields=['last_used_at', 'updated_at'])
        return token.user
