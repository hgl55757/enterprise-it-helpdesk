"""
django-helpdesk：基于 Django、面向小型企业的工单跟踪系统。
forms.py：定义创建和维护工单所用的表单。

(c) Copyright 2008 Jutda. All Rights Reserved. See LICENSE for details.
"""

import logging
from datetime import datetime
from typing import ClassVar

from django import forms
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from helpdesk import settings as helpdesk_settings
from helpdesk.decorators import is_helpdesk_staff
from helpdesk.lib import (
    convert_value,
    get_assignable_users,
    process_attachments,
    safe_template_context,
    validate_ticket_owner,
)
from helpdesk.models import (
    Checklist,
    ChecklistTemplate,
    CustomField,
    FollowUp,
    IgnoreEmail,
    Queue,
    Ticket,
    TicketCC,
    TicketCustomFieldValue,
    TicketDependency,
    UserSettings,
)
from helpdesk.settings import (
    CUSTOMFIELD_DATE_FORMAT,
    CUSTOMFIELD_DATETIME_FORMAT,
    CUSTOMFIELD_TIME_FORMAT,
    CUSTOMFIELD_TO_FIELD_DICT,
    HELPDESK_SHOW_CUSTOM_FIELDS_FOLLOW_UP_LIST,
)
from helpdesk.signals import new_ticket_done
from helpdesk.update_ticket import create_ticket_backlinks
from helpdesk.user import HelpdeskUser
from helpdesk.validators import validate_file_extension
from itservice.services import reportable_assets, set_ticket_origin

if helpdesk_settings.HELPDESK_KB_ENABLED:
    from helpdesk.models import KBItem

logger = logging.getLogger(__name__)
User = get_user_model()


class CustomFieldMixin:
    """
    将 CustomField 定义转换为实际表单字段的混入类。
    """

    def customfield_to_field(self, field, instanceargs):
        # 默认使用 TextInput 控件。
        instanceargs["widget"] = forms.TextInput(attrs={"class": "form-control"})
        # if/elif 分支优先处理特殊情况。
        if field.data_type == "varchar":
            fieldclass = forms.CharField
            instanceargs["max_length"] = field.max_length
        elif field.data_type == "text":
            fieldclass = forms.CharField
            instanceargs["widget"] = forms.Textarea(attrs={"class": "form-control"})
            instanceargs["max_length"] = field.max_length
        elif field.data_type == "integer":
            fieldclass = forms.IntegerField
            instanceargs["widget"] = forms.NumberInput(attrs={"class": "form-control"})
        elif field.data_type == "decimal":
            fieldclass = forms.DecimalField
            instanceargs["decimal_places"] = field.decimal_places
            instanceargs["max_digits"] = field.max_length
            instanceargs["widget"] = forms.NumberInput(attrs={"class": "form-control"})
        elif field.data_type == "list":
            fieldclass = forms.ChoiceField
            instanceargs["choices"] = field.get_choices()
            instanceargs["widget"] = forms.Select(attrs={"class": "form-select"})
        else:
            # 尝试从直接对应关系字典中查找。
            try:
                fieldclass = CUSTOMFIELD_TO_FIELD_DICT[field.data_type]
                # 为下列字段类型更换控件。
                if fieldclass == forms.DateField:
                    instanceargs["widget"] = forms.DateInput(
                        attrs={"class": "form-control date-field"}
                    )
                elif fieldclass == forms.DateTimeField:
                    instanceargs["widget"] = forms.DateTimeInput(
                        attrs={"class": "form-control datetime-field"}
                    )
                elif fieldclass == forms.TimeField:
                    instanceargs["widget"] = forms.TimeInput(
                        attrs={"class": "form-control time-field"}
                    )
                elif fieldclass == forms.BooleanField:
                    instanceargs["widget"] = forms.CheckboxInput(
                        attrs={"class": "form-check-input"}
                    )

            except KeyError:
                # 未找到 data_type 的对应处理方式。
                raise NameError(f"Unrecognized data_type {field.data_type}")

        self.fields[f"custom_{field.name}"] = fieldclass(**instanceargs)


class SubmitterReplyForm(forms.Form):
    """提交人只能输入回复内容；管理字段不会进入 cleaned_data。"""

    comment = forms.CharField(
        label=_("Reply"),
        strip=True,
        widget=forms.Textarea,
    )


class SubmitterReopenForm(forms.Form):
    reason = forms.CharField(
        label="重新打开原因",
        strip=True,
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 3}),
    )
    expected_status = forms.IntegerField(widget=forms.HiddenInput)


class EditTicketForm(CustomFieldMixin, forms.ModelForm):
    class Meta:
        model = Ticket
        labels: ClassVar[dict] = {"submitter_email": _("Contact email")}
        help_texts: ClassVar[dict] = {
            "submitter_email": _(
                "Changing this address does not change the linked account, but notification emails may include a ticket access link."
            ),
        }
        exclude = (
            "created",
            "modified",
            "status",
            "on_hold",
            "resolution",
            "last_escalation",
            "assigned_to",
            "submitter",
            "asset",  # 设备关联待专用表单加入范围校验后开放。
        )

    class Media:
        js = ("helpdesk/js/init_due_date.js", "helpdesk/js/init_datetime_classes.js")

    def __init__(self, *args, **kwargs):
        """
        将已定义的自定义字段添加到表单。
        """
        super().__init__(*args, **kwargs)

        # 标题长度上限为 100，编辑时也限制该长度。
        if "title" in self.fields:
            self.fields["title"].max_length = Ticket._meta.get_field("title").max_length
            self.fields["title"].widget.attrs["maxlength"] = Ticket._meta.get_field(
                "title"
            ).max_length

        # 禁用 merged_to 字段，并添加填写提示。
        self.fields["merged_to"].disabled = True
        # 禁用字段提交的值会被忽略，因此查询集仅影响显示。若使用默认管理器，会列出所有工单的 ID 与标题，泄露不可访问队列的内容；应限定到当前实际关联的值。
        self.fields["merged_to"].queryset = Ticket.objects.filter(
            pk=self.instance.merged_to_id
        )
        self.fields["merged_to"].help_text = _(
            "This ticket is merged into the selected ticket."
        )

        # 元数据纠错不能绕过转队列权限、原因和审计。
        if "queue" in self.fields:
            self.fields["queue"].disabled = True
            self.fields["queue"].queryset = Queue.objects.filter(
                pk=self.instance.queue_id
            )
            self.fields[
                "queue"
            ].help_text = "转队列请返回工单，通过回复表单填写转队列原因。"
            if Queue.objects.count() == 1:
                self.fields["queue"].initial = self.instance.queue_id
                self.fields["queue"].widget = forms.HiddenInput()

        for field in CustomField.objects.all():
            initial_value = None
            try:
                current_value = TicketCustomFieldValue.objects.get(
                    ticket=self.instance, field=field
                )
                initial_value = current_value.value
                # 尝试将固定格式字符串转换为日期时间类型。
                if "datetime" == current_value.field.data_type:
                    initial_value = datetime.strptime(
                        initial_value, CUSTOMFIELD_DATETIME_FORMAT
                    ).replace(tzinfo=timezone.get_current_timezone())
                elif "date" == current_value.field.data_type:
                    initial_value = datetime.strptime(
                        initial_value, CUSTOMFIELD_DATE_FORMAT
                    ).replace(tzinfo=timezone.get_current_timezone())
                elif "time" == current_value.field.data_type:
                    initial_value = datetime.strptime(
                        initial_value, CUSTOMFIELD_TIME_FORMAT
                    ).replace(tzinfo=timezone.get_current_timezone())
                # 布尔字段应转换为实际布尔值，而不是保留字符串。
                elif "boolean" == current_value.field.data_type:
                    initial_value = "True" == initial_value
            except (TicketCustomFieldValue.DoesNotExist, ValueError, TypeError):
                # 解析失败会抛出 ValueError，此时使用当前值；解析 None 会抛出 TypeError。
                pass
            instanceargs = {
                "label": field.label,
                "help_text": field.help_text,
                "required": field.required,
                "initial": initial_value,
            }

            self.customfield_to_field(field, instanceargs)

    def save(self, *args, **kwargs):
        for field, value in self.cleaned_data.items():
            if field.startswith("custom_"):
                field_name = field.replace("custom_", "", 1)
                customfield = CustomField.objects.get(name=field_name)
                try:
                    cfv = TicketCustomFieldValue.objects.get(
                        ticket=self.instance, field=customfield
                    )
                except ObjectDoesNotExist:
                    cfv = TicketCustomFieldValue(
                        ticket=self.instance, field=customfield
                    )

                cfv.value = convert_value(value)
                cfv.save()

        return super().save(*args, **kwargs)


class EditTicketCustomFieldForm(EditTicketForm):
    """
    复用 EditTicketForm 的逻辑，为工单自定义字段提供表单。
    """

    def __init__(self, *args, **kwargs):
        """
        将已定义的自定义字段添加到表单。
        """
        super().__init__(*args, **kwargs)

        if HELPDESK_SHOW_CUSTOM_FIELDS_FOLLOW_UP_LIST:
            fields = list(self.fields)
            for field in fields:
                if (
                    field != "id"
                    and field.replace("custom_", "", 1)
                    not in HELPDESK_SHOW_CUSTOM_FIELDS_FOLLOW_UP_LIST
                ):
                    self.fields.pop(field, None)

    def save(self, *args, **kwargs):
        # 更新工单时，保存表单会传入 FollowUp 实例，用来记录自定义字段变更。
        if "followup" in kwargs:
            followup = kwargs.pop("followup", None)

            for field, value in self.cleaned_data.items():
                if field.startswith("custom_") and value != self.fields[field].initial:
                    followup.ticketchange_set.create(
                        field=field.replace("custom_", "", 1),
                        old_value=self.fields[field].initial,
                        new_value=value,
                    )

        super().save(*args, **kwargs)

    class Meta:
        model = Ticket
        fields = (
            "id",
            "merged_to",
        )


class EditFollowUpForm(forms.ModelForm):
    copy_to_ticket = forms.BooleanField(
        required=False,
        label=_("Copy instead of moving"),
        help_text=_(
            "Keep the original follow-up and copy the title, comment and attachments to the selected ticket. No email is sent; status changes and time spent are not copied. Check Public before sharing with the destination submitter."
        ),
    )

    class Meta:
        model = FollowUp
        exclude = (
            "date",
            "user",
            "message_id",
        )

    def __init__(self, *args, **kwargs):
        """
        在此筛选未打开的工单。
        """
        super().__init__(*args, **kwargs)
        self.fields["new_status"].disabled = True
        self.fields["ticket"].queryset = Ticket.objects.filter(
            status__in=Ticket.OPEN_STATUSES
        )

    def clean(self):
        cleaned_data = super().clean()
        if (
            cleaned_data.get("copy_to_ticket")
            and not helpdesk_settings.HELPDESK_ENABLE_FOLLOWUP_COPY
        ):
            raise forms.ValidationError(_("Copying follow-ups is disabled."))
        return cleaned_data


class AbstractTicketForm(CustomFieldMixin, forms.Form):
    """
    TicketForm 与 PublicTicketForm 共用的代码和字段，不应直接使用此基类表单。
    """

    queue = forms.ChoiceField(
        widget=forms.Select(attrs={"class": "form-control"}),
        label=_("Queue"),
        required=True,
        choices=(),
    )

    title = forms.CharField(
        max_length=200,
        required=True,
        widget=forms.TextInput(attrs={"class": "form-control"}),
        label=_("Summary of the problem"),
    )

    body = forms.CharField(
        widget=forms.Textarea(attrs={"class": "form-control"}),
        label=_("Description of your issue"),
        required=True,
        help_text=_("Please be as descriptive as possible and include all details"),
    )

    priority = forms.ChoiceField(
        widget=forms.Select(attrs={"class": "form-control"}),
        choices=Ticket.PRIORITY_CHOICES,
        required=True,
        initial=getattr(settings, "HELPDESK_PUBLIC_TICKET_PRIORITY", "3"),
        label=_("Priority"),
        help_text=_("Please select a priority carefully. If unsure, leave it as '3'."),
    )

    due_date = forms.DateTimeField(
        widget=forms.TextInput(attrs={"class": "form-control", "autocomplete": "off"}),
        required=False,
        input_formats=[
            CUSTOMFIELD_DATE_FORMAT,
            CUSTOMFIELD_DATETIME_FORMAT,
            "%d/%m/%Y",
            "%m/%d/%Y",
            "%d.%m.%Y",
        ],
        label=_("Due on"),
    )

    if helpdesk_settings.HELPDESK_ENABLE_ATTACHMENTS:
        attachment = forms.FileField(
            widget=forms.FileInput(attrs={"class": "form-control-file"}),
            required=False,
            label=_("Attach File"),
            help_text=_(
                "You can attach a file to this ticket. "
                "Only file types such as plain text (.txt), "
                "a document (.pdf, .docx, or .odt), "
                "or screenshot (.png or .jpg) may be uploaded."
            ),
            validators=[validate_file_extension],
        )

    class Media:
        js = ("helpdesk/js/init_due_date.js", "helpdesk/js/init_datetime_classes.js")

    def __init__(
        self, kbcategory=None, *args, actor=None, business_create=False, **kwargs
    ):
        self.actor = actor
        self.business_create = business_create
        super().__init__(*args, **kwargs)
        if business_create and actor and actor.is_authenticated:
            requester = actor
            if is_helpdesk_staff(actor):
                self.fields["requester"] = forms.ModelChoiceField(
                    queryset=User.objects.filter(is_active=True).order_by(
                        User.USERNAME_FIELD
                    ),
                    required=False,
                    label="实际请求人（代报对象）",
                    help_text="留空表示为自己提交；代报后请核对联系邮箱，系统另行记录你是操作创建者。",
                    widget=forms.Select(attrs={"class": "form-select"}),
                )
                raw = (
                    self.data.get("requester")
                    if self.is_bound
                    else self.initial.get("requester")
                )
                if raw:
                    try:
                        requester = User.objects.filter(
                            pk=int(raw), is_active=True
                        ).first()
                    except (TypeError, ValueError):
                        requester = None
            self.fields["asset"] = forms.ModelChoiceField(
                queryset=reportable_assets(requester),
                required=False,
                label="报修设备",
                empty_label="不关联设备",
                help_text="可选本人设备或本部门公用设备；代报时按实际请求人的范围选择。",
                widget=forms.Select(attrs={"class": "form-select"}),
            )
        if helpdesk_settings.HELPDESK_KB_ENABLED and kbcategory:
            self.fields["kbitem"] = forms.ChoiceField(
                widget=forms.Select(attrs={"class": "form-control"}),
                required=False,
                label=_("Knowledge Base Item"),
                choices=[
                    (kbi.pk, kbi.title)
                    for kbi in KBItem.objects.filter(
                        category=kbcategory.pk, enabled=True
                    )
                ],
            )

    def _add_form_custom_fields(self, staff_only_filter=None):
        if staff_only_filter is None:
            queryset = CustomField.objects.all()
        else:
            queryset = CustomField.objects.filter(staff_only=staff_only_filter)

        for field in queryset:
            instanceargs = {
                "label": field.label,
                "help_text": field.help_text,
                "required": field.required,
            }

            self.customfield_to_field(field, instanceargs)

    def _set_business_submission(self, ticket, creator):
        requester = self.cleaned_data.get("requester") if self.business_create else None
        if requester and not is_helpdesk_staff(creator):
            raise ValidationError("无权替其他账号提交工单。")
        if self.actor and creator and self.actor.pk != creator.pk:
            raise ValidationError("创建账号与表单身份不一致。")
        if requester:
            requester = User.objects.get(pk=requester.pk, is_active=True)
        else:
            requester = creator if creator and creator.is_authenticated else None
        asset = self.cleaned_data.get("asset") if self.business_create else None
        if asset and not reportable_assets(requester).filter(pk=asset.pk).exists():
            raise ValidationError("设备归属或状态已改变，请刷新后重新选择。")
        ticket.submitter = requester
        ticket.asset = asset
        set_ticket_origin(ticket, creator)

    def _get_queue(self):
        # 公开提交表单会重新定义这一处理流程。
        return Queue.objects.get(id=int(self.cleaned_data["queue"]))

    def _create_ticket(self):
        queue = self._get_queue()
        kbitem = None
        if "kbitem" in self.cleaned_data:
            kbitem = KBItem.objects.get(id=int(self.cleaned_data["kbitem"]))

        ticket = Ticket(
            title=self.cleaned_data["title"],
            submitter_email=self.cleaned_data["submitter_email"],
            created=timezone.now(),
            status=Ticket.OPEN_STATUS,
            queue=queue,
            description=self.cleaned_data["body"],
            priority=self.cleaned_data.get(
                "priority", getattr(settings, "HELPDESK_PUBLIC_TICKET_PRIORITY", "3")
            ),
            due_date=self.cleaned_data.get(
                "due_date", getattr(settings, "HELPDESK_PUBLIC_TICKET_DUE_DATE", None)
            )
            or None,
            kbitem=kbitem,
        )

        return ticket, queue

    def _create_custom_fields(self, ticket):
        ticket.save_custom_field_values(self.cleaned_data)

    def _create_follow_up(self, ticket, title, user=None):
        followup = FollowUp(
            ticket=ticket,
            title=title,
            date=timezone.now(),
            public=True,
            comment=self.cleaned_data["body"],
        )
        if user:
            followup.user = user
        return followup

    def _attach_files_to_follow_up(self, followup):
        files = self.cleaned_data.get("attachment")
        if files:
            files = process_attachments(followup, [files], allow_partial=False)
        return files

    @staticmethod
    def _send_messages(ticket, queue, followup, files, user=None):
        context = safe_template_context(ticket)
        context["comment"] = followup.comment

        roles = {
            "submitter": ("newticket_submitter", context),
            "new_ticket_cc": ("newticket_cc", context),
            "ticket_cc": ("newticket_cc", context),
        }
        if (
            ticket.assigned_to
            and ticket.assigned_to.usersettings_helpdesk.email_on_ticket_assign
        ):
            roles["assigned_to"] = ("assigned_owner", context)
        sent_to = set()
        ticket.send(
            roles,
            sent_to=sent_to,
            fail_silently=True,
            files=files,
        )
        followup.email_recipients = sorted(sent_to)
        followup.save()


class TicketForm(AbstractTicketForm):
    """
    供注册用户使用的工单表单。
    """

    queue_change_reason = forms.CharField(
        required=False, strip=True, label="转队列原因"
    )

    submitter_email = forms.EmailField(
        required=False,
        label=_("Contact email"),
        widget=forms.TextInput(attrs={"class": "form-control", "type": "email"}),
        help_text=_(
            "Used for ticket notifications, which may include a ticket access link. Enter an authorized recipient's address."
        ),
    )
    assigned_to = forms.ChoiceField(
        widget=(
            forms.Select(attrs={"class": "form-control"})
            if not helpdesk_settings.HELPDESK_CREATE_TICKET_HIDE_ASSIGNED_TO
            else forms.HiddenInput()
        ),
        required=False,
        label=_("Case owner"),
        help_text=_(
            "If you select an owner other than yourself, they'll be "
            "e-mailed details of this ticket immediately."
        ),
        choices=(),
    )

    def __init__(
        self, instance=None, queue_choices=None, body_reqd=True, *args, **kwargs
    ):
        """
        将已定义的自定义字段添加到表单。视图通过 get_form_kwargs() 注入额外初始化参数；调用 super() 前应取出这些参数，因为 Django BaseForm 仅接受指定参数，否则会报错。
        """
        super().__init__(*args, **kwargs)
        if queue_choices:
            self.fields["queue"].choices = queue_choices
            # 仅有一个可选队列时隐藏字段，并使用默认选项。
            # to it.
            if len(queue_choices) == 1:
                self.initial["queue"] = queue_choices[0][0]
                self.fields["queue"].widget = forms.HiddenInput()
        self.fields["body"].required = body_reqd
        self.fields["assigned_to"].choices = [("", "--------")] + [
            (u.id, u.get_username())
            for u in get_assignable_users(
                helpdesk_settings.HELPDESK_STAFF_ONLY_TICKET_OWNERS
            )
        ]
        self._add_form_custom_fields()

    def clean(self):
        cleaned = super().clean()
        # 详情页快速分派使用 owner，创建页使用 assigned_to；两种入口均需校验。
        owner = self.data.get("owner", "-1")
        try:
            owner_id = int(owner)
            if owner_id not in (-1, 0):
                validate_ticket_owner(User.objects.get(pk=owner_id))
        except (TypeError, ValueError, User.DoesNotExist, ValidationError):
            self.add_error(
                None, _("Select an active user eligible for ticket assignment.")
            )
        return cleaned

    def save(self, user):
        """
        保存并返回 Ticket 对象。
        """

        ticket, queue = self._create_ticket()
        # 只信任视图传入的登录用户，不从表单数据读取提交账号。
        self._set_business_submission(ticket, user)
        if self.cleaned_data["assigned_to"]:
            try:
                u = User.objects.get(id=self.cleaned_data["assigned_to"])
                ticket.assigned_to = validate_ticket_owner(u)
            except User.DoesNotExist:
                ticket.assigned_to = None
        ticket.save()

        self._create_custom_fields(ticket)

        if self.cleaned_data["assigned_to"]:
            title = _("Ticket Opened & Assigned to %(name)s") % {
                "name": ticket.get_assigned_to or _("<invalid user>")
            }
        else:
            title = _("Ticket Opened")
        followup = self._create_follow_up(ticket, title=title, user=user)
        followup.save()

        if helpdesk_settings.HELPDESK_ENABLE_ATTACHMENTS:
            files = self._attach_files_to_follow_up(followup)
        else:
            files = None

        self._send_messages(
            ticket=ticket, queue=queue, followup=followup, files=files, user=user
        )

        create_ticket_backlinks(ticket, followup, user=user)

        # TicketForm.save 完成后发送信号。
        new_ticket_done.send(sender="TicketForm", ticket=ticket)

        return ticket


class PublicTicketForm(AbstractTicketForm):
    """
    供所有用户使用的公开工单创建表单。
    """

    submitter_email = forms.EmailField(
        widget=forms.TextInput(attrs={"class": "form-control", "type": "email"}),
        required=True,
        label=_("Contact email"),
        help_text=_(
            "Required for ticket notifications, which may include a ticket access link. This email does not determine the linked account."
        ),
    )

    def __init__(self, hidden_fields=(), readonly_fields=(), *args, **kwargs):
        """
        将非工作人员专用的自定义字段添加到表单。
        """
        super().__init__(*args, **kwargs)
        self._add_form_custom_fields(False)

        for field in self.fields:
            if field in hidden_fields:
                self.fields[field].widget = forms.HiddenInput()
            if field in readonly_fields:
                self.fields[field].disabled = True

        field_deletion_table = {
            "queue": "HELPDESK_PUBLIC_TICKET_QUEUE",
            "priority": "HELPDESK_PUBLIC_TICKET_PRIORITY",
            "due_date": "HELPDESK_PUBLIC_TICKET_DUE_DATE",
        }

        for field_name, field_setting_key in field_deletion_table.items():
            has_settings_default_value = getattr(settings, field_setting_key, None)
            if has_settings_default_value is not None or (
                "HELPDESK_PUBLIC_TICKET_DUE_DATE" == field_setting_key
                and hasattr(settings, field_setting_key)
            ):
                del self.fields[field_name]

        public_queues = Queue.objects.filter(allow_public_submission=True)

        if len(public_queues) == 0:
            logger.warning(
                "There are no public queues defined - public ticket creation is impossible"
            )

        if "queue" in self.fields:
            self.fields["queue"].choices = [("", "--------")] + [
                (q.id, q.title) for q in public_queues
            ]

    def _get_queue(self):
        if getattr(settings, "HELPDESK_PUBLIC_TICKET_QUEUE", None) is not None:
            # 公开提交时强制使用预定义队列。
            public_queue = Queue.objects.filter(
                slug=settings.HELPDESK_PUBLIC_TICKET_QUEUE
            ).first()
            if not public_queue:
                logger.fatal(
                    "Public queue '%s' is configured as default but can't be found",
                    settings.HELPDESK_PUBLIC_TICKET_QUEUE,
                )
            return public_queue
        else:
            # 获取用户提交的队列。
            return Queue.objects.get(id=int(self.cleaned_data["queue"]))

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("queue") is not None or "queue" not in self.fields:
            try:
                validate_ticket_owner(self._get_queue().default_owner)
            except ValidationError as error:
                self.add_error(None, error)
        return cleaned

    def save(self, user):
        """
        保存并返回 Ticket 对象。
        """
        ticket, queue = self._create_ticket()
        # 只信任视图传入的登录用户，不从表单数据读取提交账号。
        self._set_business_submission(ticket, user)
        if queue.default_owner and not ticket.assigned_to:
            ticket.assigned_to = validate_ticket_owner(queue.default_owner)
        ticket.save()

        self._create_custom_fields(ticket)

        followup = self._create_follow_up(
            ticket, title=_("Ticket Opened Via Web"), user=user
        )
        followup.save()

        files = self._attach_files_to_follow_up(followup)

        self._send_messages(ticket=ticket, queue=queue, followup=followup, files=files)

        create_ticket_backlinks(ticket, followup, user=user)

        # PublicTicketForm.save 完成后发送信号。
        new_ticket_done.send(sender="PublicTicketForm", ticket=ticket)

        return ticket


class UserSettingsForm(forms.ModelForm):
    class Meta:
        model = UserSettings
        exclude: ClassVar[list] = ["user", "settings_pickled"]


class EmailIgnoreForm(forms.ModelForm):
    class Meta:
        model = IgnoreEmail
        fields = ("queues", "name", "email_address", "keep_in_mailbox")
        widgets: ClassVar[dict[str, forms.Widget]] = {
            "queues": forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
            "name": forms.TextInput(attrs={"class": "form-control"}),
            "email_address": forms.EmailInput(attrs={"class": "form-control"}),
            "keep_in_mailbox": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }


class TicketCCForm(forms.ModelForm):
    """
    将邮箱地址或系统用户添加为工单抄送关注者，用于处理 POST 请求。
    """

    class Meta:
        model = TicketCC
        exclude = ("ticket",)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["user"].queryset = get_assignable_users(
            helpdesk_settings.HELPDESK_STAFF_ONLY_TICKET_CC
        )


class TicketCCUserForm(forms.ModelForm):
    """
    将系统用户添加为工单抄送关注者。
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["user"].queryset = get_assignable_users(
            helpdesk_settings.HELPDESK_STAFF_ONLY_TICKET_CC
        )

    class Meta:
        model = TicketCC
        exclude = (
            "ticket",
            "email",
        )


class TicketCCEmailForm(forms.ModelForm):
    """
    将邮箱地址添加为工单抄送关注者。
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

    class Meta:
        model = TicketCC
        exclude = (
            "ticket",
            "user",
        )


class TicketDependencyForm(forms.ModelForm):
    """
    将另一张工单添加为当前工单的依赖。
    """

    class Meta:
        model = TicketDependency
        fields = ("depends_on",)

    def __init__(self, ticket, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # 仅允许未关闭工单，并排除自身、已有依赖及上级依赖工单。
        self.fields["depends_on"].queryset = (
            Ticket.objects.filter(status__in=Ticket.OPEN_STATUSES)
            .exclude(id=ticket.id)
            .exclude(depends_on__ticket=ticket)
            .exclude(ticketdependency__depends_on=ticket)
        )


class TicketResolvesForm(forms.ModelForm):
    """
    将当前工单添加为另一张工单的依赖。
    """

    class Meta:
        model = TicketDependency
        fields = ("ticket",)

    def __init__(self, ticket, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # 仅允许未关闭工单，并排除自身、已有依赖及上级依赖工单。
        self.fields["ticket"].queryset = (
            Ticket.objects.filter(status__in=Ticket.OPEN_STATUSES)
            .exclude(id=ticket.id)
            .exclude(depends_on__ticket=ticket)
            .exclude(ticketdependency__depends_on=ticket)
        )


class MultipleTicketSelectForm(forms.Form):
    tickets = forms.ModelMultipleChoiceField(
        label=_("Tickets to merge"),
        queryset=Ticket.objects.none(),
        widget=forms.SelectMultiple(attrs={"class": "form-control"}),
    )

    def __init__(self, *args, user=None, **kwargs):
        """
        将选项限制为 user 可访问的工单。merge_tickets() 已拒绝合并无权访问的队列工单，但选择器曾列出全部未合并工单的 ID 与标题。传入用户后，不能合并的工单也不再展示。
        """
        super().__init__(*args, **kwargs)
        tickets = (
            HelpdeskUser(user).accessible_tickets()
            if user is not None
            else Ticket.objects.none()
        )
        self.fields["tickets"].queryset = tickets.filter(merged_to=None)

    def clean_tickets(self):
        tickets = self.cleaned_data.get("tickets")
        if len(tickets) < 2:
            raise ValidationError(_("Please choose at least 2 tickets."))
        if len(tickets) > 4:
            raise ValidationError(_("Impossible to merge more than 4 tickets..."))
        queues = tickets.order_by("queue").distinct().values_list("queue", flat=True)
        if len(queues) != 1:
            raise ValidationError(
                _(
                    "All selected tickets must share the same queue in order to be merged."
                )
            )
        return tickets


class ChecklistTemplateForm(forms.ModelForm):
    name = forms.CharField(
        widget=forms.TextInput(attrs={"class": "form-control"}),
        required=True,
    )
    task_list = forms.JSONField(widget=forms.HiddenInput())

    class Meta:
        model = ChecklistTemplate
        fields = ("name", "task_list")

    def clean_task_list(self):
        task_list = self.cleaned_data["task_list"]
        return [task.strip() for task in task_list]


class ChecklistForm(forms.ModelForm):
    name = forms.CharField(
        widget=forms.TextInput(attrs={"class": "form-control"}),
        required=True,
    )

    class Meta:
        model = Checklist
        fields = ("name",)


class CreateChecklistForm(ChecklistForm):
    checklist_template = forms.ModelChoiceField(
        label=_("Template"),
        queryset=ChecklistTemplate.objects.all(),
        widget=forms.Select(attrs={"class": "form-control"}),
        required=False,
    )

    class Meta(ChecklistForm.Meta):
        fields = ("checklist_template", "name")


class FormControlDeleteFormSet(forms.BaseInlineFormSet):
    deletion_widget = forms.CheckboxInput(attrs={"class": "form-check-input"})
