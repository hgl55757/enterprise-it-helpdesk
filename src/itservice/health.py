"""供容器探针读取的最小就绪状态，不暴露连接信息。"""

from django.db import DatabaseError, connection
from django.http import JsonResponse
from django.views.decorators.http import require_GET


@require_GET
def readiness(request):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            ready = cursor.fetchone() == (1,)
    except DatabaseError:
        ready = False
    response = JsonResponse({"ready": ready}, status=200 if ready else 503)
    response["Cache-Control"] = "no-store"
    return response
