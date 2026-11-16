"""验证部门设备约束、访问范围和新增工单来源关联，不改真实演示数据。"""

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.test import TestCase
from django.urls import reverse

from helpdesk.forms import EditTicketForm
from helpdesk.models import Queue, Ticket
from itservice.models import Asset, Department, EmployeeProfile
from itservice.services import department_for, reportable_assets


class BusinessModelTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.owner = User.objects.create_user(username="owner")
        self.other = User.objects.create_user(username="other")
        self.finance = Department.objects.create(code=" fin ", name="财务部")
        self.it = Department.objects.create(code="IT", name="IT部")

    def asset(self, code="PC-001", **kwargs):
        return Asset.objects.create(
            asset_code=code, name="Test asset", department=self.finance, **kwargs
        )

    def test_department_codes_normalized_and_unique(self):
        self.assertEqual(self.finance.code, "FIN")
        with self.assertRaises(ValidationError):
            Department.objects.create(code="fin", name="Duplicate")

    def test_empty_employee_numbers_do_not_conflict(self):
        one = EmployeeProfile.objects.create(user=self.owner, employee_no="  ")
        two = EmployeeProfile.objects.create(user=self.other)
        self.assertIsNone(one.employee_no)
        self.assertIsNone(two.employee_no)

    def test_employee_number_normalization_and_uniqueness(self):
        profile = EmployeeProfile.objects.create(user=self.owner, employee_no=" e001 ")
        self.assertEqual(profile.employee_no, "E001")
        with self.assertRaises(ValidationError):
            EmployeeProfile.objects.create(user=self.other, employee_no="e001")

    def test_account_without_profile_has_no_department(self):
        self.assertIsNone(department_for(self.owner))

    def test_inactive_department_blocks_new_assignments_but_keeps_history(self):
        profile = EmployeeProfile.objects.create(
            user=self.owner, department=self.finance
        )
        asset = self.asset()
        self.finance.is_active = False
        self.finance.save()
        profile.phone = "12345"
        profile.save()
        asset.name = "Existing record updated"
        asset.save()
        with self.assertRaises(ValidationError):
            EmployeeProfile.objects.create(user=self.other, department=self.finance)
        with self.assertRaises(ValidationError):
            self.asset(code="PC-NEW")

    def test_asset_code_normalized_unique_and_not_editable(self):
        asset = self.asset(code=" pc-001 ")
        self.assertEqual(asset.asset_code, "PC-001")
        with self.assertRaises(ValidationError):
            self.asset(code="pc-001")
        asset.asset_code = "PC-002"
        with self.assertRaises(ValidationError):
            asset.save()
        asset.refresh_from_db()
        self.assertEqual(asset.asset_code, "PC-001")

    def test_invalid_foreign_keys_raise_validation_errors(self):
        with self.assertRaises(ValidationError):
            EmployeeProfile.objects.create(user=self.owner, department_id=999999)
        with self.assertRaises(ValidationError):
            Asset.objects.create(
                asset_code="BAD-DEPT", name="Bad", department_id=999999
            )
        with self.assertRaises(ValidationError):
            self.asset(assigned_to_id=999999, status=Asset.Status.IN_USE)

    def test_missing_required_strings_are_validation_errors(self):
        with self.assertRaises(ValidationError):
            Department.objects.create(code=None, name=None)
        with self.assertRaises(ValidationError):
            Asset.objects.create(asset_code=None, name=None, department=self.finance)

    def test_personal_in_use_requires_active_user(self):
        with self.assertRaises(ValidationError):
            self.asset(status=Asset.Status.IN_USE)
        self.owner.is_active = False
        self.owner.save()
        with self.assertRaises(ValidationError):
            self.asset(status=Asset.Status.IN_USE, assigned_to=self.owner)

    def test_shared_asset_cannot_have_personal_user(self):
        with self.assertRaises(ValidationError):
            self.asset(usage_type=Asset.UsageType.SHARED, assigned_to=self.owner)

    def test_database_prevents_shared_asset_personal_assignment(self):
        asset = self.asset(usage_type=Asset.UsageType.SHARED)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Asset.objects.filter(pk=asset.pk).update(assigned_to=self.owner)

    def test_retired_asset_and_ticket_history_are_preserved(self):
        asset = self.asset()
        queue = Queue.objects.create(title="Support", slug="biz")
        ticket = Ticket.objects.create(title="History", queue=queue, asset=asset)
        asset.status = Asset.Status.RETIRED
        asset.save()
        with self.assertRaises(ProtectedError):
            asset.delete()
        ticket.refresh_from_db()
        self.assertEqual(ticket.asset_id, asset.pk)

    def test_reportable_assets_are_own_or_current_department_shared(self):
        EmployeeProfile.objects.create(user=self.owner, department=self.finance)
        own = self.asset("OWN", assigned_to=self.owner, status=Asset.Status.IN_USE)
        shared = self.asset("SHARED", usage_type=Asset.UsageType.SHARED)
        self.asset("OTHER", assigned_to=self.other, status=Asset.Status.IN_USE)
        Asset.objects.create(
            asset_code="IT-SHARED",
            name="Other department",
            department=self.it,
            usage_type=Asset.UsageType.SHARED,
        )
        self.asset("RETIRED", assigned_to=self.owner, status=Asset.Status.RETIRED)
        self.assertSetEqual(set(reportable_assets(self.owner)), {own, shared})

    def test_missing_profile_allows_own_assets_only(self):
        own = self.asset("OWN", assigned_to=self.owner)
        self.asset("SHARED", usage_type=Asset.UsageType.SHARED)
        self.assertEqual(list(reportable_assets(self.owner)), [own])

    def test_inactive_user_has_no_reportable_assets(self):
        self.asset(assigned_to=self.owner)
        self.owner.is_active = False
        self.owner.save()
        self.assertFalse(reportable_assets(self.owner).exists())

    def test_inactive_department_shared_assets_not_reportable(self):
        EmployeeProfile.objects.create(user=self.owner, department=self.finance)
        self.asset(usage_type=Asset.UsageType.SHARED)
        self.finance.is_active = False
        self.finance.save()
        self.assertFalse(reportable_assets(self.owner).exists())

    def test_existing_user_preferences_are_separate_from_business_profile(self):
        preferences = self.owner.usersettings_helpdesk
        profile = EmployeeProfile.objects.create(
            user=self.owner, department=self.finance
        )
        self.assertEqual(preferences.user_id, profile.user_id)
        self.assertEqual(profile.department, self.finance)


class TicketBusinessOriginTests(TestCase):
    fixtures = ("emailtemplate.json",)

    def setUp(self):
        User = get_user_model()
        self.owner = User.objects.create_user(
            username="owner", email="owner@example.com"
        )
        self.staff = User.objects.create_user(
            username="staff", is_staff=True, is_superuser=True
        )
        self.finance = Department.objects.create(code="FIN", name="财务部")
        self.profile = EmployeeProfile.objects.create(
            user=self.owner, department=self.finance
        )
        self.queue = Queue.objects.create(
            title="Support", slug="business", allow_public_submission=True
        )

    def submit(self, user):
        if user:
            self.client.force_login(user)
        else:
            self.client.logout()
        response = self.client.post(
            reverse("helpdesk:submit"),
            {
                "title": "New origin",
                "queue": self.queue.pk,
                "body": "Description",
                "submitter_email": self.owner.email,
                "priority": 3,
            },
        )
        self.assertEqual(response.status_code, 302)
        return Ticket.objects.get(title="New origin")

    def test_authenticated_creation_records_actor_and_department(self):
        ticket = self.submit(self.owner)
        self.assertEqual(ticket.created_by_id, self.owner.pk)
        self.assertEqual(ticket.submitter_id, self.owner.pk)
        self.assertEqual(ticket.requester_department_id, self.finance.pk)
        self.assertIsNone(ticket.asset_id)

    def test_department_change_does_not_rewrite_ticket_snapshot(self):
        ticket = self.submit(self.owner)
        other = Department.objects.create(code="OPS", name="运营部")
        self.profile.department = other
        self.profile.save()
        ticket.refresh_from_db()
        self.assertEqual(ticket.requester_department_id, self.finance.pk)

    def test_anonymous_does_not_claim_email_owner_department(self):
        ticket = self.submit(None)
        self.assertIsNone(ticket.submitter_id)
        self.assertIsNone(ticket.created_by_id)
        self.assertIsNone(ticket.requester_department_id)

    def test_legacy_ticket_new_relations_default_to_null(self):
        ticket = Ticket.objects.create(title="Legacy", queue=self.queue)
        self.assertIsNone(ticket.created_by_id)
        self.assertIsNone(ticket.requester_department_id)
        self.assertIsNone(ticket.asset_id)

    def test_generic_edit_cannot_change_new_origin_or_asset_fields(self):
        form = EditTicketForm(
            instance=Ticket.objects.create(title="Legacy", queue=self.queue)
        )
        for name in ("created_by", "requester_department", "asset"):
            self.assertNotIn(name, form.fields)

    def test_asset_admin_is_available_to_superuser(self):
        self.client.force_login(self.staff)
        for model in ("department", "employeeprofile", "asset"):
            self.assertEqual(
                self.client.get(
                    reverse(f"admin:itservice_{model}_changelist")
                ).status_code,
                200,
            )

    def test_ordinary_staff_cannot_manage_company_inventory(self):
        self.staff.is_superuser = False
        self.staff.save()
        self.client.force_login(self.staff)
        for model in ("department", "employeeprofile", "asset"):
            self.assertEqual(
                self.client.get(
                    reverse(f"admin:itservice_{model}_changelist")
                ).status_code,
                403,
            )

    def test_department_and_creator_are_protected_by_ticket_history(self):
        ticket = self.submit(self.owner)
        with self.assertRaises(ProtectedError):
            self.finance.delete()
        with self.assertRaises(ProtectedError):
            self.owner.delete()
        self.assertTrue(Ticket.objects.filter(pk=ticket.pk).exists())
