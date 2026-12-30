import os

from django.core.asgi import get_asgi_application

os.environ.setdefault(
    "DJANGO_SETTINGS_MODULE",
    "Backend.settings",
)

django_asgi_app = get_asgi_application()

from django.conf import settings

from channels.routing import (
    ProtocolTypeRouter,
    URLRouter,
)

from channels.security.websocket import OriginValidator

from groups.routing import (
    websocket_urlpatterns as group_websocket_urlpatterns,
)

from notifications.routing import (
    websocket_urlpatterns as notification_websocket_urlpatterns,
)


websocket_urlpatterns = [
    *group_websocket_urlpatterns,
    *notification_websocket_urlpatterns,
]


application = ProtocolTypeRouter({
    "http": django_asgi_app,

    "websocket": OriginValidator(
        URLRouter(websocket_urlpatterns),
        settings.CORS_ALLOWED_ORIGINS,
    ),
})