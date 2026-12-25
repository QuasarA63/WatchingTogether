from django.conf import settings
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth import login, logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Count, Max, Prefetch
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST
from apps.mcp.models import MCPToken
from apps.reviews.models import Review
from apps.content.models import ContentItem, UserContentItem
from apps.groups.models import Group
from apps.users.forms import RegisterForm, AccountForm


def home(request):
    """
    Главная страница: последние отзывы, популярный контент
    и объекты с публичными комментариями.
    """
    latest_reviewed_items = ContentItem.objects.filter(
        is_active=True,
        reviews__isnull=False,
    ).select_related('category', 'parent').annotate(
        last_review_at=Max('reviews__created_at'),
        reviews_count=Count('reviews'),
    ).prefetch_related(
        Prefetch(
            'reviews',
            queryset=Review.objects.select_related('user', 'group').order_by('-created_at'),
        )
    ).order_by('-last_review_at')[:8]

    popular_content = ContentItem.objects.filter(
        is_active=True,
        parent__isnull=True,
    ).prefetch_related(
        'reviews'
    ).order_by('-created_at')[:8]

    # Объекты с публичными комментариями (для всех, включая неавторизованных)
    public_entries = UserContentItem.objects.filter(
        is_public=True,
        comment__gt='',
        content_item__is_active=True,
    ).select_related('user', 'content_item', 'content_item__category').order_by('-updated_at')[:10]

    context = {
        'latest_reviewed_items': latest_reviewed_items,
        'popular_content': popular_content,
        'public_entries': public_entries,
    }
    return render(request, 'pages/home.html', context)


def register_view(request):
    """
    Страница регистрации.
    """
    if request.user.is_authenticated:
        return redirect('home')

    if request.method == 'POST':
        form = RegisterForm(request.POST)
        if form.is_valid():
            user = form.save()
            login(request, user)
            messages.success(request, _('Добро пожаловать, %(username)s! Регистрация прошла успешно.') % {'username': user.username})
            return redirect('home')
    else:
        form = RegisterForm()

    return render(request, 'pages/register.html', {'form': form})


def logout_view(request):
    """
    Выход из системы (GET и POST).
    """
    logout(request)
    messages.info(request, _('Вы вышли из системы.'))
    return redirect('home')


@login_required
def profile_view(request):
    """
    Страница профиля текущего пользователя.
    """
    user_reviews = Review.objects.filter(
        user=request.user
    ).select_related('content_item', 'group').order_by('-created_at')

    paginator = Paginator(user_reviews, 10)
    page_number = request.GET.get('page')
    reviews_page = paginator.get_page(page_number)

    user_groups = request.user.member_groups.all()

    mcp_tokens = list(request.user.mcp_tokens.all())
    active_mcp_tokens_count = sum(1 for token in mcp_tokens if token.is_active)

    # Сырой токен хранится в сессии до первого показа и удаляется из неё
    # при отображении профиля, чтобы его нельзя было увидеть повторно.
    mcp_new_token = request.session.pop('mcp_new_token', None)

    context = {
        'reviews_page': reviews_page,
        'user_groups': user_groups,
        'mcp_tokens': mcp_tokens,
        'mcp_active_tokens_count': active_mcp_tokens_count,
        'mcp_token_limit': MCPToken.MAX_ACTIVE_PER_USER,
        'mcp_new_token': mcp_new_token,
        'mcp_endpoint_url': getattr(
            settings, 'MCP_PUBLIC_URL', 'https://wt.larimaritgroup.ru/mcp'
        ),
    }
    return render(request, 'pages/profile.html', context)


@login_required
@require_POST
def mcp_token_create(request):
    """
    Создание персонального MCP-токена из профиля.

    Сырой токен не сохраняется в БД (только хеш) и не логируется;
    он один раз передаётся через сессию на страницу профиля.
    """
    name = (request.POST.get('name') or '').strip()
    if not name:
        messages.error(request, _('Укажите название токена.'))
        return redirect('profile')
    if len(name) > 100:
        messages.error(request, _('Название токена не должно превышать 100 символов.'))
        return redirect('profile')

    active_count = MCPToken.objects.filter(user=request.user, is_active=True).count()
    if active_count >= MCPToken.MAX_ACTIVE_PER_USER:
        messages.error(
            request,
            _('Достигнут лимит активных токенов (%(limit)s). Отключите неиспользуемый токен.')
            % {'limit': MCPToken.MAX_ACTIVE_PER_USER},
        )
        return redirect('profile')

    token, raw_token = MCPToken.generate(user=request.user, name=name)
    request.session['mcp_new_token'] = raw_token
    messages.success(request, _('MCP-токен «%(name)s» создан.') % {'name': token.name})
    return redirect('profile')


@login_required
@require_POST
def mcp_token_deactivate(request, pk):
    """
    Отключение своего MCP-токена (без удаления — сохраняется история).
    """
    token = get_object_or_404(MCPToken, pk=pk, user=request.user)
    if token.is_active:
        token.is_active = False
        token.save(update_fields=['is_active', 'updated_at'])
        messages.info(request, _('Токен «%(name)s» отключён.') % {'name': token.name or token.prefix})
    else:
        messages.info(request, _('Токен уже отключён.'))
    return redirect('profile')


@login_required
def profile_edit_view(request):
    """
    Редактирование профиля пользователя (логин, email, пароль, личные данные, аватар).
    """
    if request.method == 'POST':
        form = AccountForm(request.POST, request.FILES, instance=request.user)
        if form.is_valid():
            user = form.save()
            # Если пароль был изменён, обновляем сессию, чтобы не разлогинило
            if form.cleaned_data.get('new_password'):
                update_session_auth_hash(request, user)
                messages.success(request, _('Пароль успешно изменён.'))
            else:
                messages.success(request, _('Профиль обновлён.'))
            return redirect('profile')
    else:
        form = AccountForm(instance=request.user)

    return render(request, 'pages/profile_edit.html', {'form': form})
