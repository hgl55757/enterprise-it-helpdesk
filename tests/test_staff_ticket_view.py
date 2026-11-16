from http import HTTPStatus

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import resolve, reverse

from helpdesk.forms import CreateChecklistForm, EditTicketCustomFieldForm, TicketForm
from helpdesk.models import FollowUp, FollowUpAttachment, Queue, Ticket

User = get_user_model()


class StaffTicketViewTests(TestCase):
    """
    工作人员工单详情视图测试。
    """

    def setUp(self):
        self.staff_user = User.objects.create_user(
            username="staffuser1", password="testpass123", is_staff=True
        )
        self.queue = Queue.objects.create(title="Products", slug="products")
        self.ticket = Ticket.objects.create(
            title="Product not received",
            submitter_email="test@example.com",
            queue=self.queue,
        )
        self.url = reverse("helpdesk:view", kwargs={"ticket_id": self.ticket.id})
        self.template = "helpdesk/ticket.html"

    def test_url_resolves_correct_view(self):
        match = resolve(self.url)
        self.assertEqual(match.url_name, "view")

    def test_anonymous_user_cannot_access(self):
        # 准备测试数据。
        login_url = "{}?next={}".format(reverse("helpdesk:login"), self.url)

        # 操作：匿名用户直接访问工单详情地址。
        r = self.client.get(self.url)

        # 断言：重定向到登录页面。
        self.assertEqual(r.status_code, HTTPStatus.FOUND)
        self.assertRedirects(r, login_url)
        self.assertTemplateNotUsed(self.template)

    def test_staff_user_can_access_ticket_details(self):
        # 准备：工作人员登录。
        self.client.force_login(self.staff_user)

        # 执行操作。
        r = self.client.get(self.url)

        # 检查结果。
        self.assertEqual(r.status_code, HTTPStatus.OK)
        self.assertTemplateUsed(r, self.template)
        self.assertNotContains(r, "I should not be on this page")

        # 检查基本详情。
        self.assertContains(r, self.ticket.title)
        self.assertEqual(r.context["ticket"], self.ticket)

        # 检查上下文中的表单。
        self.assertIsInstance(r.context["form"], TicketForm)
        self.assertIsInstance(r.context["checklist_form"], CreateChecklistForm)
        self.assertIsInstance(r.context["customfields_form"], EditTicketCustomFieldForm)

    def test_staff_user_can_assign_ticket_to_herself(self):
        # 准备：工作人员登录，并构造 POST 领取地址。

        self.client.force_login(self.staff_user)
        take_url = reverse("helpdesk:take", args=[self.ticket.pk])

        # 确认新工单尚未分配。
        self.assertIsNone(self.ticket.assigned_to)

        # 操作：工作人员领取此工单。
        r = self.client.post(take_url, follow=True)

        # 检查结果。
        self.ticket.refresh_from_db()

        self.assertEqual(r.status_code, HTTPStatus.OK)
        self.assertRedirects(r, self.url)
        self.assertEqual(self.ticket.assigned_to, self.staff_user)

    def _add_attachments(self, count):
        followup = FollowUp.objects.create(ticket=self.ticket, title="Followup")
        for i in range(count):
            FollowUpAttachment.objects.create(
                followup=followup,
                file=SimpleUploadedFile(f"file{i}.txt", b"content"),
            )

    def test_few_attachments_shown_without_collapse(self):
        self.client.force_login(self.staff_user)
        self._add_attachments(3)

        r = self.client.get(self.url)

        self.assertEqual(r.context["ticket_attachments"].count(), 3)
        self.assertNotContains(r, "older attachment")

    def test_many_attachments_are_collapsed(self):
        self.client.force_login(self.staff_user)
        self._add_attachments(8)

        r = self.client.get(self.url)

        self.assertEqual(r.context["ticket_attachments"].count(), 8)
        self.assertContains(r, "Show 5 older attachments")
        self.assertContains(r, 'id="olderAttachments"')
