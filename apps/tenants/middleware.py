from collections.abc import Callable

from django.http import HttpRequest, HttpResponse

from . import context


class TenantContextMiddleware:
    """Guarantees each request starts and ends with no company context.

    The company itself is chosen per API view (``CompanyScopedMixin``), after authentication,
    from the ``X-Company-ID`` header and the user's memberships.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        context.clear()
        try:
            return self.get_response(request)
        finally:
            context.clear()
