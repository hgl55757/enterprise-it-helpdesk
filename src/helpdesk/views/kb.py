"""
django-helpdesk 公开知识库视图：按分类展示常见问题与解决方案。

(c) Copyright 2008 Jutda. All Rights Reserved. See LICENSE for details.
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseRedirect,
)
from django.shortcuts import get_object_or_404, render
from django.utils.translation import gettext as _
from django.views.decorators.clickjacking import xframe_options_exempt
from django.views.decorators.http import require_POST

from helpdesk import settings as helpdesk_settings
from helpdesk import user
from helpdesk.models import KBCategory, KBItem


def index(request: HttpRequest) -> HttpResponse:
    """
    按分类展示公开知识库文章。
    TODO：可在此增加最受欢迎文章列表。
    """

    huser = user.huser_from_request(request)
    ctx = {
        "kb_categories": huser.get_allowed_kb_categories(),
        "helpdesk_settings": helpdesk_settings,
    }
    return render(request, "helpdesk/kb_index.html", ctx)


def category(request: HttpRequest, slug: str, iframe=False) -> HttpResponse:
    """
    列出指定分类中的所有知识库文章。
    """

    category = get_object_or_404(KBCategory, slug__iexact=slug)

    if not user.huser_from_request(request).can_access_kbcategory(category):
        raise Http404

    staff = request.user.is_authenticated and request.user.is_staff
    items = category.kbitem_set.filter(enabled=True)
    selected_item = request.GET.get("kbitem", None)

    try:
        selected_item = int(selected_item)
    except TypeError:
        pass

    qparams = request.GET.copy()
    qparams.pop("kbitem", None)

    template = "helpdesk/kb_category.html"
    if iframe:
        template = "helpdesk/kb_category_iframe.html"

    ctx = {
        "category": category,
        "items": items,
        "selected_item": selected_item,
        "query_param_string": qparams.urlencode(),
        "helpdesk_settings": helpdesk_settings,
        "iframe": iframe,
        "staff": staff,
    }

    return render(request, template, ctx)


@xframe_options_exempt
def category_iframe(request: HttpRequest, slug: str) -> HttpResponse:
    """
    在 iframe 中渲染知识库分类详情。
    """
    return category(request, slug, iframe=True)


@require_POST
@login_required
def vote(request: HttpRequest, item_id: int, vote: str) -> HttpResponse:
    """
    对知识库答案投赞成票或反对票。
    """

    voter = request.user
    item = get_object_or_404(KBItem, pk=item_id)
    has_upvoted = item.voted_by.contains(voter)
    has_downvoted = item.downvoted_by.contains(voter)

    if vote == "up":
        # 用户此前未赞成，现在选择赞成。
        if not has_upvoted:
            item.votes += 1
            item.recommendations += 1
            item.voted_by.add(voter)

        # 用户此前反对，现在改为赞成。
        if has_downvoted:
            item.votes = max(item.votes - 1, 0)
            item.downvoted_by.remove(voter)

    if vote == "down":
        # 用户此前未反对，现在选择反对。
        if not has_downvoted:
            item.votes += 1
            item.downvoted_by.add(voter)

        # 用户此前赞成，现在改为反对。
        if has_upvoted:
            item.votes = max(item.votes - 1, 0)
            item.recommendations = max(item.recommendations - 1, 0)
            item.voted_by.remove(voter)

    item.save()
    messages.success(request, _("Vote registered successfully"), fail_silently=True)

    return HttpResponseRedirect(item.get_absolute_url())
