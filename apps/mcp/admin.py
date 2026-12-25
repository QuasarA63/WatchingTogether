from django.contrib import admin

from .models import MCPToken


@admin.register(MCPToken)
class MCPTokenAdmin(admin.ModelAdmin):
    list_display = ['user', 'name', 'prefix', 'is_active', 'last_used_at', 'created_at']
    list_filter = ['is_active', 'created_at']
    search_fields = ['user__username', 'name', 'prefix']
    fields = ['user', 'name', 'prefix', 'is_active', 'last_used_at', 'created_at', 'updated_at']
    readonly_fields = ['user', 'name', 'prefix', 'last_used_at', 'created_at', 'updated_at']
    actions = ['deactivate_tokens', 'activate_tokens']

    def has_add_permission(self, request):
        # Токены создаются через management-команду create_mcp_token,
        # чтобы сырой токен был показан пользователю один раз.
        return False

    @admin.action(description='Деактивировать выбранные токены')
    def deactivate_tokens(self, request, queryset):
        updated = queryset.update(is_active=False)
        self.message_user(request, f'Деактивировано токенов: {updated}')

    @admin.action(description='Активировать выбранные токены')
    def activate_tokens(self, request, queryset):
        updated = queryset.update(is_active=True)
        self.message_user(request, f'Активировано токенов: {updated}')
