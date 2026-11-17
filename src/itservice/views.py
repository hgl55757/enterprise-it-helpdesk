"""设备只按本人、公用范围或已授权工单访问，不开放匿名设备库。"""

from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.http import require_GET

from helpdesk.decorators import is_helpdesk_staff
from helpdesk.models import Ticket
from helpdesk.user import HelpdeskUser

from .models import Asset
from .services import reportable_assets


def visible_tickets(user):
    allowed = Q(submitter=user)
    if is_helpdesk_staff(user):
        huser = HelpdeskUser(user)
        # Q()表示没有过滤条件，Django把它与其他Q合并时会忽略它，
        # 不能把“全部可访问”当作SQL TRUE参加OR，否则退化成仅本人。
        if huser.has_full_access():
            return Ticket.objects.all()
        allowed |= huser.accessible_tickets_q()
    return Ticket.objects.filter(allowed)


def visible_assets(user):
    if user.is_superuser:
        return Asset.objects.all()
    return Asset.objects.filter(
        Q(pk__in=reportable_assets(user).values("pk"))
        | Q(pk__in=visible_tickets(user).exclude(asset=None).values("asset_id"))
    )


@login_required
@require_GET
def asset_list(request):
    assets = visible_assets(request.user).select_related("department", "assigned_to")
    return render(request, "itservice/assets.html", {"assets": assets})


@login_required
@require_GET
def asset_detail(request, asset_id):
    asset = get_object_or_404(
        visible_assets(request.user).select_related("department", "assigned_to"),
        pk=asset_id,
    )
    tickets = (
        visible_tickets(request.user)
        .filter(asset=asset)
        .select_related("queue")
        .order_by("-created", "-pk")
    )
    rows = []
    for ticket in tickets:
        if is_helpdesk_staff(request.user) and HelpdeskUser(
            request.user
        ).can_access_ticket(ticket):
            url = ticket.get_absolute_url()
        else:
            url = reverse("helpdesk:public_view") + "?ticket=" + str(ticket.pk)
        rows.append((ticket, url))
    return render(
        request,
        "itservice/asset_detail.html",
        {
            "asset": asset,
            "ticket_rows": rows,
            "can_report": reportable_assets(request.user).filter(pk=asset.pk).exists(),
        },
    )


@login_required
@require_GET
def asset_options(request):
    requester = request.user
    raw = request.GET.get("requester")
    if raw:
        if not is_helpdesk_staff(request.user):
            raise PermissionDenied
        try:
            requester = get_object_or_404(get_user_model(), pk=int(raw), is_active=True)
        except (TypeError, ValueError):
            raise PermissionDenied from None
    return JsonResponse(
        {
            "assets": [
                {"id": asset.pk, "label": str(asset)}
                for asset in reportable_assets(requester)
            ]
        }
    )
