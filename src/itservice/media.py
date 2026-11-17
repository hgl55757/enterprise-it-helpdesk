"""按工单/知识库权限提供下载，不以存储路径或文件名作为授权凭据。"""

from pathlib import PurePosixPath

from django.conf import settings
from django.http import FileResponse, Http404
from django.utils.cache import patch_cache_control
from django.utils.crypto import constant_time_compare
from django.views.decorators.http import require_safe

from helpdesk.decorators import is_helpdesk_staff
from helpdesk.models import FollowUpAttachment, KBIAttachment
from helpdesk.user import HelpdeskUser


def can_download_followup(request, attachment):
    ticket = attachment.followup.ticket
    user = request.user
    if user.is_authenticated and user.is_active:
        if is_helpdesk_staff(user) and HelpdeskUser(user).can_access_ticket(ticket):
            return True
        if attachment.followup.public and ticket.submitter_id == user.pk:
            return True
    key = request.GET.get("key", "")
    email = request.GET.get("email", "")
    return bool(
        attachment.followup.public
        and key
        and email
        and constant_time_compare(key.casefold(), ticket.secret_key.casefold())
        and constant_time_compare(
            email.casefold(), (ticket.submitter_email or "").casefold()
        )
    )


@require_safe
def download(request, name):
    if "\\" in name or ".." in PurePosixPath(name).parts or name.startswith("/"):
        raise Http404
    attachment = (
        FollowUpAttachment.objects.select_related("followup__ticket__queue")
        .filter(file=name)
        .first()
    )
    if attachment is not None:
        allowed = can_download_followup(request, attachment)
    else:
        attachment = (
            KBIAttachment.objects.select_related("kbitem__category__queue")
            .filter(file=name)
            .first()
        )
        allowed = bool(
            attachment
            and attachment.kbitem.enabled
            and HelpdeskUser(request.user).can_access_kbcategory(
                attachment.kbitem.category
            )
        )
    if not allowed:
        raise Http404
    try:
        source = attachment.file.open("rb")
    except (FileNotFoundError, OSError):
        raise Http404 from None
    filename = attachment.filename.replace("\\", "/").rsplit("/", 1)[-1]
    response = FileResponse(
        source,
        as_attachment=True,
        filename=filename,
        content_type="application/octet-stream",
    )
    patch_cache_control(response, private=True, no_store=True)
    response["X-Content-Type-Options"] = "nosniff"
    response["Referrer-Policy"] = "no-referrer"
    return response


class ProtectedMediaMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        prefix = settings.MEDIA_URL
        if request.path_info.startswith(prefix):
            return download(request, request.path_info[len(prefix) :])
        return self.get_response(request)


class SafeAccessLogMiddleware:
    """原附件路径包含工单密钥，日志用固定占位路径而非真实存储名。"""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.META["itservice_log_path"] = (
            "/media/[protected]"
            if request.path_info.startswith(settings.MEDIA_URL)
            else request.path_info
        )
        return self.get_response(request)
