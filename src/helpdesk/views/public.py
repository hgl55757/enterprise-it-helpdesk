"""
django-helpdesk 公开端视图，例如面向非工作人员、无需认证的页面；具体限制由各视图及配置决定。

(c) Copyright 2008-2026 Jutda. All Rights Reserved. See LICENSE for details.
"""

import logging
from importlib import import_module
from urllib.parse import quote

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.exceptions import (
    ImproperlyConfigured,
    ObjectDoesNotExist,
    PermissionDenied,
    ValidationError,
)
from django.db import transaction
from django.db.models import Prefetch
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.clickjacking import xframe_options_exempt
from django.views.decorators.csrf import csrf_exempt, csrf_protect
from django.views.decorators.http import require_POST
from django.views.generic.base import TemplateView
from django.views.generic.edit import FormView

from helpdesk import settings as helpdesk_settings
from helpdesk.decorators import is_helpdesk_staff, protect_view
from helpdesk.forms import SubmitterReopenForm, SubmitterReplyForm
from helpdesk.lib import text_is_spam
from helpdesk.models import Queue, Ticket, TicketChange, UserSettings
from helpdesk.user import huser_from_request
from helpdesk.views import abstract_views, staff

logger = logging.getLogger(__name__)


def create_ticket(request, *args, **kwargs):
    if is_helpdesk_staff(request.user):
        return staff.CreateTicketView.as_view()(request, *args, **kwargs)
    else:
        return protect_view(CreateTicketView.as_view())(request, *args, **kwargs)


class BaseCreateTicketView(abstract_views.AbstractCreateTicketMixin, FormView):
    enable_business_fields = True

    def get_form_class(self):
        try:
            the_module, the_form_class = (
                helpdesk_settings.HELPDESK_PUBLIC_TICKET_FORM_CLASS.rsplit(".", 1)
            )
            the_module = import_module(the_module)
            the_form_class = getattr(the_module, the_form_class)
        except Exception as e:
            raise ImproperlyConfigured(
                f"Invalid custom form class {helpdesk_settings.HELPDESK_PUBLIC_TICKET_FORM_CLASS}"
            ) from e
        return the_form_class

    def dispatch(self, *args, **kwargs):
        request = self.request
        if (
            not request.user.is_authenticated
            and helpdesk_settings.HELPDESK_REDIRECT_TO_LOGIN_BY_DEFAULT
        ):
            return HttpResponseRedirect(reverse("login"))

        if is_helpdesk_staff(request.user) or (
            request.user.is_authenticated
            and helpdesk_settings.HELPDESK_ALLOW_NON_STAFF_TICKET_UPDATE
        ):
            try:
                if request.user.usersettings_helpdesk.login_view_ticketlist:
                    return HttpResponseRedirect(reverse("helpdesk:list"))
                else:
                    return HttpResponseRedirect(reverse("helpdesk:dashboard"))
            except UserSettings.DoesNotExist:
                return HttpResponseRedirect(reverse("helpdesk:dashboard"))
        return super().dispatch(*args, **kwargs)

    def get_initial(self):
        initial_data = super().get_initial()

        # 为公开工单添加预定义数据。
        if hasattr(settings, "HELPDESK_PUBLIC_TICKET_QUEUE"):
            # 获取请求的队列，不存在时返回错误。
            try:
                initial_data["queue"] = Queue.objects.get(
                    slug=settings.HELPDESK_PUBLIC_TICKET_QUEUE,
                    allow_public_submission=True,
                ).id
            except Queue.DoesNotExist as e:
                logger.fatal(
                    "Public queue '%s' is configured as default but can't be found",
                    settings.HELPDESK_PUBLIC_TICKET_QUEUE,
                )
                raise ImproperlyConfigured("Wrong public queue configuration") from e
        if hasattr(settings, "HELPDESK_PUBLIC_TICKET_PRIORITY"):
            initial_data["priority"] = settings.HELPDESK_PUBLIC_TICKET_PRIORITY
        if hasattr(settings, "HELPDESK_PUBLIC_TICKET_DUE_DATE"):
            initial_data["due_date"] = settings.HELPDESK_PUBLIC_TICKET_DUE_DATE
        return initial_data

    def get_form_kwargs(self, *args, **kwargs):
        kwargs = super().get_form_kwargs(*args, **kwargs)
        if "_hide_fields_" in self.request.GET:
            kwargs["hidden_fields"] = self.request.GET.get("_hide_fields_", "").split(
                ","
            )
        kwargs["actor"] = self.request.user
        kwargs["business_create"] = self.enable_business_fields
        kwargs["readonly_fields"] = self.request.GET.get("_readonly_fields_", "").split(
            ","
        )
        return kwargs

    def form_valid(self, form):
        request = self.request
        if text_is_spam(form.cleaned_data["body"], request):
            # 此提交被判定为垃圾内容，不予保存。
            return render(request, template_name="helpdesk/public_spam.html")
        else:
            ticket = form.save(
                user=self.request.user if self.request.user.is_authenticated else None
            )
            try:
                return HttpResponseRedirect(
                    "{}?ticket={}&email={}&key={}".format(
                        reverse("helpdesk:public_view"),
                        ticket.ticket_for_url,
                        quote(ticket.submitter_email),
                        ticket.secret_key,
                    )
                )
            except ValueError:
                # 处理工单编号不是整数的输入。
                return HttpResponseRedirect(reverse("helpdesk:home"))


class CreateTicketIframeView(BaseCreateTicketView):
    # iframe 保留原匿名兼容用途，不扩展到免 CSRF 的代报或设备关联。
    enable_business_fields = False
    template_name = "helpdesk/public_create_ticket_iframe.html"

    @csrf_exempt
    @xframe_options_exempt
    def dispatch(self, *args, **kwargs):
        return super().dispatch(*args, **kwargs)

    def form_valid(self, form):
        if super().form_valid(form).status_code == 302:
            return HttpResponseRedirect(reverse("helpdesk:success_iframe"))


class SuccessIframeView(TemplateView):
    template_name = "helpdesk/success_iframe.html"

    @xframe_options_exempt
    def dispatch(self, *args, **kwargs):
        return super().dispatch(*args, **kwargs)


class CreateTicketView(BaseCreateTicketView):
    template_name = "helpdesk/public_create_ticket.html"

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        # 为表单添加错误 CSS 类，使错误在页面中更明显。
        form.error_css_class = "text-danger"
        return form


class Homepage(CreateTicketView):
    template_name = "helpdesk/public_homepage.html"

    def get(self, request, *args, **kwargs):
        # 登录员工直接进入日常工作页；匿名介绍页、POST提交和工作人员偏好保留。
        if (
            request.user.is_authenticated
            and request.user.is_active
            and not is_helpdesk_staff(request.user)
        ):
            return HttpResponseRedirect(reverse("helpdesk:my-tickets"))
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["kb_categories"] = huser_from_request(
            self.request
        ).get_allowed_kb_categories()
        return context


class SearchForTicketView(TemplateView):
    template_name = "helpdesk/public_view_form.html"

    def get(self, request, *args, **kwargs):
        if (
            hasattr(settings, "HELPDESK_VIEW_A_TICKET_PUBLIC")
            and settings.HELPDESK_VIEW_A_TICKET_PUBLIC
        ):
            context = self.get_context_data(**kwargs)
            return self.render_to_response(context)
        else:
            raise PermissionDenied(
                "Public viewing of tickets without a secret key is forbidden."
            )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        request = self.request
        email = request.GET.get("email", None)
        error_message = kwargs.get("error_message", None)

        context.update(
            {
                "ticket": False,
                "email": email,
                "error_message": error_message,
                "helpdesk_settings": helpdesk_settings,
            }
        )
        return context


class ViewTicket(TemplateView):
    template_name = "helpdesk/public_view_ticket.html"

    def get(self, request, *args, **kwargs):
        ticket_req = request.GET.get("ticket", None)
        email = request.GET.get("email", None)
        key = request.GET.get("key", "")

        if not ticket_req:
            if ticket_req is None and email is None:
                return SearchForTicketView.as_view()(request)
            else:
                return SearchForTicketView.as_view()(
                    request, _("Missing ticket ID or e-mail address. Please try again.")
                )

        try:
            _queue, ticket_id = Ticket.queue_and_id_from_query(ticket_req)
            ticket = None
            if request.user.is_authenticated:
                ticket = Ticket.objects.filter(
                    id=ticket_id, submitter=request.user
                ).first()
            if ticket is None:
                # 旧工单及匿名／邮件访问仍需邮箱和访问密钥；相同邮箱不授予账号所有权。
                if not email or not key:
                    raise Ticket.DoesNotExist
                ticket = Ticket.objects.get(
                    id=ticket_id, submitter_email__iexact=email, secret_key__iexact=key
                )
            email = ticket.submitter_email or ""
        except (ObjectDoesNotExist, ValueError):
            return SearchForTicketView.as_view()(
                request, _("Invalid ticket ID or e-mail address. Please try again.")
            )

        return self.render_ticket(ticket, email, key)

    def render_ticket(self, ticket, email, key, reply_form=None, status=200):
        """正常查看和回复校验失败时共用页面，仅查询公开处理记录。"""
        followups = (
            ticket.followup_set.public_followups()
            .select_related("user")
            .prefetch_related(
                Prefetch(
                    "ticketchange_set",
                    queryset=TicketChange.objects.public(),
                    to_attr="public_changes",
                ),
                "followupattachment_set",
            )
        )

        # 准备模板渲染上下文。
        context = {
            "key": key,
            "mail": email,
            "ticket": ticket,
            "followups": followups,
            "helpdesk_settings": helpdesk_settings,
            "next": self.get_next_url(ticket.pk),
            "can_submitter_reply": (
                self.request.user.is_authenticated
                and self.request.user.is_active
                and ticket.submitter_id == self.request.user.pk
            ),
            "can_submitter_reopen": (
                self.request.user.is_authenticated
                and self.request.user.is_active
                and ticket.submitter_id == self.request.user.pk
                and ticket.status in (Ticket.RESOLVED_STATUS, Ticket.CLOSED_STATUS)
            ),
            "reopen_form": getattr(
                self,
                "reopen_form",
                SubmitterReopenForm(initial={"expected_status": ticket.status}),
            ),
            "reply_form": reply_form
            if reply_form is not None
            else SubmitterReplyForm(),
        }
        return self.render_to_response(context, status=status)

    def get_next_url(self, ticket_id):
        redirect_url = ""
        if (
            is_helpdesk_staff(self.request.user)
            or helpdesk_settings.HELPDESK_NAVIGATION_ENABLED
        ):
            redirect_url = reverse("helpdesk:view", args=[ticket_id])
        return redirect_url


@require_POST
@csrf_protect
def close_ticket(request, ticket_id):
    """保留账号和邮件密钥两种确认资格，但关闭必须使用带 CSRF 的 POST。"""
    with transaction.atomic():
        ticket = get_object_or_404(Ticket.objects.select_for_update(), pk=ticket_id)
        owns_ticket = (
            request.user.is_authenticated
            and request.user.is_active
            and ticket.submitter_id == request.user.pk
        )
        if not owns_ticket and not (
            request.POST.get("mail")
            and request.POST.get("key")
            and Ticket.objects.filter(
                pk=ticket.pk,
                submitter_email__iexact=request.POST["mail"],
                secret_key__iexact=request.POST["key"],
            ).exists()
        ):
            from django.http import Http404

            raise Http404
        if ticket.status != Ticket.CLOSED_STATUS:
            if ticket.status != Ticket.RESOLVED_STATUS or not ticket.can_be_resolved:
                return HttpResponse(
                    _("This ticket cannot be closed in its current state."), status=409
                )
            from helpdesk.update_ticket import update_ticket

            update_ticket(
                request.user,
                ticket,
                public=True,
                comment=_("Submitter accepted resolution and closed ticket"),
                sla_event_kind="system",
                new_status=Ticket.CLOSED_STATUS,
            )
    if owns_ticket:
        return HttpResponseRedirect(
            reverse("helpdesk:public_view") + "?ticket=" + str(ticket.pk)
        )
    return HttpResponseRedirect(ticket.ticket_url)


@login_required
@require_POST
@csrf_protect
def submitter_reopen(request, ticket_id):
    if not request.user.is_active:
        raise PermissionDenied
    ticket = get_object_or_404(Ticket, pk=ticket_id, submitter=request.user)
    form = SubmitterReopenForm(request.POST)
    if form.is_valid():
        with transaction.atomic():
            ticket = get_object_or_404(
                Ticket.objects.select_for_update(), pk=ticket_id, submitter=request.user
            )
            if ticket.status != form.cleaned_data[
                "expected_status"
            ] or ticket.status not in (Ticket.RESOLVED_STATUS, Ticket.CLOSED_STATUS):
                return HttpResponse(
                    _("The ticket status has changed. Refresh before reopening it."),
                    status=409,
                )
            from helpdesk.lib import validate_ticket_owner
            from helpdesk.update_ticket import update_ticket

            owner = -1
            if ticket.assigned_to_id:
                try:
                    validate_ticket_owner(ticket.assigned_to)
                except ValidationError:
                    owner = 0
            update_ticket(
                request.user,
                ticket,
                comment=_("Ticket reopened by submitter: ")
                + form.cleaned_data["reason"],
                public=True,
                new_status=Ticket.REOPENED_STATUS,
                owner=owner,
                submitter_reply=True,
                sla_event_kind="system",
            )
        return HttpResponseRedirect(
            reverse("helpdesk:public_view") + "?ticket=" + str(ticket.pk)
        )
    view = ViewTicket()
    view.setup(request)
    view.reopen_form = form
    return view.render_ticket(ticket, ticket.submitter_email or "", "", status=400)


@login_required
@require_POST
def submitter_reply(request, ticket_id):
    """登录的提交人回复本人账号关联的工单，不接受管理字段或密钥认领。"""
    if not request.user.is_active:
        raise PermissionDenied
    ticket = get_object_or_404(Ticket, pk=ticket_id, submitter=request.user)
    form = SubmitterReplyForm(request.POST)
    if form.is_valid():
        from helpdesk.update_ticket import update_ticket

        try:
            with transaction.atomic():
                # 再次核对归属，避免校验后工单已被重新绑定。
                ticket = get_object_or_404(
                    Ticket.objects.select_for_update(),
                    pk=ticket_id,
                    submitter=request.user,
                )
                update_ticket(
                    request.user,
                    ticket,
                    comment=form.cleaned_data["comment"],
                    files=(
                        request.FILES.getlist("attachment")
                        if helpdesk_settings.HELPDESK_ENABLE_ATTACHMENTS
                        else None
                    ),
                    public=True,
                    submitter_reply=True,
                )
        except ValidationError as error:
            form.add_error(None, error)
            ticket.refresh_from_db()
        except OSError:
            logger.exception("Attachment storage failed for ticket %s", ticket.pk)
            form.add_error(None, _("Attachment storage failed. Please try again."))
            ticket.refresh_from_db()
        else:
            # 使用账号授权返回详情，不把工单密钥放进新链接。
            return HttpResponseRedirect(
                reverse("helpdesk:public_view") + "?ticket=" + str(ticket.pk)
            )

    view = ViewTicket()
    view.setup(request)
    return view.render_ticket(
        ticket, ticket.submitter_email or "", "", reply_form=form, status=400
    )


class MyTickets(TemplateView):
    template_name = "helpdesk/my_tickets.html"

    def get(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return HttpResponseRedirect(reverse("helpdesk:login"))

        context = self.get_context_data(**kwargs)
        return self.render_to_response(context)


def change_language(request: HttpRequest) -> HttpResponse:
    """
    渲染切换语言表单的简单视图。
    """

    next = request.GET.get("return_to", "")
    return render(request, "helpdesk/public_change_language.html", {"next": next})
