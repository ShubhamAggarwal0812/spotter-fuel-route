"""Give Django REST Framework's own errors the same JSON shape as the API's errors."""
from rest_framework.views import exception_handler


def api_exception_handler(exc, context):
    response = exception_handler(exc, context)
    if response is not None and isinstance(response.data, dict) and "detail" in response.data:
        detail = response.data["detail"]
        response.data = {"error": {"code": getattr(detail, "code", "error"), "message": str(detail)}}
    return response
