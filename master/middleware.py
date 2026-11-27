"""Demo mode: no login screen.

While REBATEHUB_DEMO_MODE is on, every request runs as a built-in "demo" user, so the app and the
edit screens open straight away. Change history records "demo" as the person who made each change.

When the app is hosted on the company web platform, turn demo mode off (environment variable
REBATEHUB_DEMO_MODE=0) and plug in the platform's sign-in instead – for example Django's
RemoteUserMiddleware if the platform passes the signed-in user in a header. History will then
record real names.
"""
from django.conf import settings
from django.contrib.auth import get_user_model

DEMO_USERNAME = "demo"


def get_demo_user():
    User = get_user_model()
    user, created = User.objects.get_or_create(
        username=DEMO_USERNAME, defaults={"is_staff": True, "is_superuser": True, "first_name": "Demo"})
    if created:
        user.set_unusable_password()
        user.save(update_fields=["password"])
    return user


class DemoUserMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if getattr(settings, "REBATEHUB_DEMO_MODE", False):
            request.user = get_demo_user()
        return self.get_response(request)
