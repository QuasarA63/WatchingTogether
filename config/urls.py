"""
URL configuration for Watching Together project.
"""

from django.contrib import admin
from django.urls import path, include
from django.conf import settings
from django.conf.urls.static import static
from django.conf.urls.i18n import i18n_patterns
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView
from apps.mcp.views import MCPView

urlpatterns = [
    path('admin/', admin.site.urls),
    
    # API
    path('api/v1/', include('apps.api.urls')),

    # MCP server (Model Context Protocol, Streamable HTTP)
    path('mcp', MCPView.as_view(), name='mcp'),
    path('mcp/', MCPView.as_view()),
    path('api/mcp', MCPView.as_view(), name='api-mcp'),
    
    # API Documentation
    path('api/schema/', SpectacularAPIView.as_view(), name='schema'),
    path('api/docs/', SpectacularSwaggerView.as_view(url_name='schema'), name='swagger-ui'),
    
    # Language switching
    path('i18n/', include('django.conf.urls.i18n')),
]

urlpatterns += i18n_patterns(
    # Web pages (Django Templates)
    path('', include('apps.core.urls')),
    path('groups/', include('apps.groups.urls')),
    path('content/', include('apps.content.urls')),
    path('reviews/', include('apps.reviews.urls')),
    path('notifications/', include('apps.notifications.urls')),
    prefix_default_language=False,
)

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
    urlpatterns += static(settings.STATIC_URL, document_root=settings.STATIC_ROOT)
    
    # Debug toolbar
    if 'debug_toolbar' in settings.INSTALLED_APPS:
        import debug_toolbar
        urlpatterns = [
            path('__debug__/', include(debug_toolbar.urls)),
        ] + urlpatterns
