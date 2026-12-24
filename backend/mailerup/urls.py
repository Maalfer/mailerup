from django.contrib import admin
from django.urls import path, include
from apps.accounts.views import (
    CookieTokenObtainView, CookieTokenRefreshView, CookieTokenLogoutView,
    throttled_admin_login,
)
from apps.analytics.views import (
    UnsubscribeView, TrackOpenView, TrackClickView,
    TrackAutoOpenView, TrackAutoClickView, TrackVisitView,
)
from apps.forms.views import SubscribeTokenView, SubscribeView, VerifySubscriptionView
from apps.campaigns.views import serve_resource
from apps.subscribers.views import PublicAddSubscriberView
from apps.integrations.webhooks import PurchaseWebhookView

urlpatterns = [
    # Login del admin de Django con el MISMO throttle "login" (10/min) que la
    # API. Debe ir ANTES de admin.site.urls para que capture /admin/login/;
    # reverse('admin:login') sigue resolviendo igual (delega en admin.site.login).
    # Sin este wrapper, /admin/login/ era la única vista de login sin límite
    # (CWE-307): permitía adivinar contraseñas de cuentas staff sin throttle.
    path('admin/login/', throttled_admin_login),
    path('admin/', admin.site.urls),
    # Public endpoints embedded in emails (must be clean URLs)
    path('u/<str:token>/', UnsubscribeView.as_view(), name='public-unsubscribe'),
    path('o/<str:token>/', TrackOpenView.as_view(), name='track-open'),
    path('c/<str:token>/', TrackClickView.as_view(), name='track-click'),
    path('oa/<str:token>/', TrackAutoOpenView.as_view(), name='track-auto-open'),
    path('ca/<str:token>/', TrackAutoClickView.as_view(), name='track-auto-click'),
    path('t/v/', TrackVisitView.as_view(), name='track-visit'),
    # Public resource serving (files attached to campaigns)
    path('recurso/<str:name>/', serve_resource, name='serve-resource'),
    # Public form endpoints
    path('subscribe/token/', SubscribeTokenView.as_view(), name='public-subscribe-token'),
    path('subscribe/<uuid:form_id>/', SubscribeView.as_view(), name='public-subscribe'),
    path('verify-subscription/<str:token>/', VerifySubscriptionView.as_view(), name='verify-subscription'),
    # Auth
    path('api/auth/token/', CookieTokenObtainView.as_view(), name='token_obtain'),
    path('api/auth/token/refresh/', CookieTokenRefreshView.as_view(), name='token_refresh'),
    path('api/auth/logout/', CookieTokenLogoutView.as_view(), name='token_logout'),
    path('api/auth/', include('apps.accounts.urls')),
    # External API-key endpoint: crea suscriptores con Authorization: Bearer <key>
    path('api/public/subscribers/', PublicAddSubscriberView.as_view(), name='public-add-subscriber'),
    # Webhook genérico de compra (secreto compartido, ver PURCHASE_WEBHOOK_SECRET)
    path('api/webhooks/purchase/', PurchaseWebhookView.as_view(), name='purchase-webhook'),
    # Apps
    path('api/subscribers/', include('apps.subscribers.urls')),
    path('api/campaigns/', include('apps.campaigns.urls')),
    path('api/analytics/', include('apps.analytics.urls')),
    path('api/forms/', include('apps.forms.urls')),
    path('api/automations/', include('apps.automations.urls')),
]
