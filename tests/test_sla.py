"""SLA采用自然时间、策略快照与独立历史轮次，不改动真实业务数据库。"""

import logging
from datetime import timedelta
from email.message import EmailMessage
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.urls import reverse

from helpdesk.copy_followup import copy_followup
from helpdesk.email import create_object_from_email_message
from helpdesk.models import FollowUp, Queue, Ticket
from helpdesk.ticket_hold import set_ticket_hold
from helpdesk.update_ticket import update_ticket
from itservice.models import SlaCycle, SlaPolicy, TicketSLA
from itservice.sla import record_update, refresh_breaches, start_sla


class SlaCalculationTests(TestCase):
    fixtures = ("emailtemplate.json",)

    def setUp(self):
        User = get_user_model()
        self.owner = User.objects.create_user(
            username="requester", email="requester@example.com"
        )
        self.worker = User.objects.create_user(
            username="worker", is_staff=True, email="worker@example.com"
        )
        self.queue = Queue.objects.create(
            title="Support", slug="sla-support", allow_public_submission=True
        )
        self.ticket = Ticket.objects.create(
            title="SLA ticket",
            queue=self.queue,
            submitter=self.owner,
            submitter_email=self.owner.email,
            priority=3,
        )
        self.tracker = TicketSLA.objects.get(ticket=self.ticket)
        self.started = self.tracker.started_at

    def reload(self):
        self.ticket.refresh_from_db()
        self.tracker.refresh_from_db()
        return self.tracker.cycles.latest("number")

    def event(
        self,
        *,
        at=None,
        actor=None,
        public=True,
        comment="Repair verified",
        kind="reply",
        status=None,
    ):
        old_status = self.ticket.status
        followup = FollowUp.objects.create(
            ticket=self.ticket,
            user=actor or self.worker,
            public=public,
            comment=comment,
            date=at or self.started,
        )
        if status is not None:
            self.ticket.status = status
        record_update(
            self.ticket,
            followup=followup,
            actor=actor or self.worker,
            comment=comment,
            public=public,
            event_kind=kind,
            at=at or self.started,
            old_status=old_status,
        )
        self.ticket.save()
        self.reload()
        return followup

    def test_five_default_policies_and_independent_deadlines(self):
        expected = {
            1: (15, 240),
            2: (30, 480),
            3: (120, 1440),
            4: (240, 4320),
            5: (480, 7200),
        }
        for priority, (response_minutes, resolution_minutes) in expected.items():
            policy = SlaPolicy.objects.get(priority=priority)
            self.assertEqual(
                (policy.response_minutes, policy.resolution_minutes),
                (response_minutes, resolution_minutes),
            )
        cycle = self.reload()
        self.assertEqual(
            self.tracker.response_due_at - self.started, timedelta(hours=2)
        )
        self.assertEqual(
            cycle.resolution_due_at - cycle.started_at, timedelta(hours=24)
        )
        self.assertEqual(cycle.number, 1)
        self.assertTrue(self.tracker.response_applicable)

    def test_policy_rejects_nonpositive_time_and_invalid_priority(self):
        for attrs in (
            {"priority": 0, "response_minutes": 15, "resolution_minutes": 240},
            {"priority": 1, "response_minutes": 0, "resolution_minutes": 240},
            {"priority": 1, "response_minutes": 15, "resolution_minutes": -1},
        ):
            policy = SlaPolicy.objects.get(priority=1)
            for name, value in attrs.items():
                setattr(policy, name, value)
            with self.subTest(attrs=attrs), self.assertRaises(ValidationError):
                policy.full_clean()

    def test_start_is_idempotent_and_cycle_numbers_are_database_unique(self):
        start_sla(self.ticket, at=self.started + timedelta(days=3))
        self.assertEqual(TicketSLA.objects.filter(ticket=self.ticket).count(), 1)
        cycle = self.reload()
        self.assertEqual(self.tracker.cycles.count(), 1)
        with self.assertRaises(IntegrityError), transaction.atomic():
            duplicate = SlaCycle.objects.get(pk=cycle.pk)
            duplicate.pk = None
            SlaCycle.objects.bulk_create([duplicate])

    def test_policy_and_midcycle_priority_changes_preserve_snapshots(self):
        cycle = self.reload()
        before = (self.tracker.response_due_at, cycle.resolution_due_at)
        policy = SlaPolicy.objects.get(priority=3)
        policy.response_minutes = 5
        policy.resolution_minutes = 10
        policy.save()
        self.ticket.priority = 1
        self.ticket.save()
        cycle = self.reload()
        self.assertEqual(
            (self.tracker.response_due_at, cycle.resolution_due_at), before
        )
        self.assertEqual((self.tracker.priority, cycle.priority), (3, 3))
        future = Ticket.objects.create(title="New ticket", queue=self.queue, priority=3)
        future_sla = TicketSLA.objects.get(ticket=future)
        self.assertEqual(
            future_sla.response_due_at - future_sla.started_at, timedelta(minutes=5)
        )

    def test_public_reply_at_deadline_passes_and_first_reply_stays_first(self):
        at = self.tracker.response_due_at
        first = self.event(at=at)
        self.assertEqual(self.tracker.first_response_at, at)
        self.assertEqual(self.tracker.first_response_followup_id, first.pk)
        self.assertIsNone(self.tracker.response_breached_at)
        self.event(at=at + timedelta(hours=2))
        self.assertEqual(self.tracker.first_response_at, at)
        self.assertEqual(self.tracker.first_response_followup_id, first.pk)

    def test_late_reply_records_breach_even_without_prior_scan(self):
        due = self.tracker.response_due_at
        self.event(at=due + timedelta(seconds=1))
        self.assertEqual(self.tracker.response_breached_at, due)
        self.assertEqual(self.tracker.first_response_at, due + timedelta(seconds=1))

    def test_private_self_created_system_and_empty_replies_do_not_count(self):
        for attrs in (
            {"public": False},
            {"actor": self.owner},
            {"kind": "created"},
            {"kind": "system"},
            {"comment": "  "},
        ):
            with self.subTest(attrs=attrs):
                self.event(at=self.started + timedelta(minutes=1), **attrs)
                self.assertIsNone(self.tracker.first_response_at)
        self.owner.is_staff = True
        self.owner.save()
        self.event(actor=self.owner)
        self.assertIsNone(self.tracker.first_response_at)

    def test_inactive_staff_does_not_count_as_first_response(self):
        self.worker.is_active = False
        self.worker.save()
        self.event()
        self.assertIsNone(self.tracker.first_response_at)

    def test_followup_from_another_ticket_cannot_supply_response_source(self):
        other = Ticket.objects.create(title="Other", queue=self.queue)
        followup = FollowUp.objects.create(
            ticket=other, user=self.worker, public=True, comment="Other reply"
        )
        record_update(
            self.ticket,
            followup=followup,
            actor=self.worker,
            comment="Other reply",
            public=True,
            at=self.started,
        )
        self.reload()
        self.assertIsNone(self.tracker.first_response_at)

    def test_scan_uses_strict_deadline_and_only_appends_breaches_once(self):
        due = self.tracker.response_due_at
        refresh_breaches(at=due)
        self.reload()
        self.assertIsNone(self.tracker.response_breached_at)
        result = refresh_breaches(at=due + timedelta(seconds=1))
        self.reload()
        self.assertEqual(self.tracker.response_breached_at, due)
        self.assertGreaterEqual(result["response"], 1)
        again = refresh_breaches(at=due + timedelta(seconds=2))
        self.assertEqual(again["response"], 0)
        cycle = self.reload()
        refresh_breaches(at=cycle.resolution_due_at + timedelta(seconds=1))
        cycle = self.reload()
        self.assertEqual(cycle.resolution_breached_at, cycle.resolution_due_at)

    def test_public_resolution_can_be_first_response_and_complete_cycle(self):
        at = self.started + timedelta(minutes=30)
        self.event(at=at, status=Ticket.RESOLVED_STATUS)
        cycle = self.reload()
        self.assertEqual(self.tracker.first_response_at, at)
        self.assertEqual(cycle.completed_at, at)
        self.assertEqual(cycle.completion_kind, "resolved")
        self.assertIsNone(cycle.resolution_breached_at)

    def test_resolution_at_deadline_passes_but_late_resolution_breaches(self):
        cycle = self.reload()
        due = cycle.resolution_due_at
        self.event(at=due, status=Ticket.RESOLVED_STATUS)
        cycle = self.reload()
        self.assertIsNone(cycle.resolution_breached_at)
        self.event(
            at=due + timedelta(hours=1), kind="system", status=Ticket.REOPENED_STATUS
        )
        reopened = self.reload()
        self.event(
            at=reopened.resolution_due_at + timedelta(seconds=1),
            status=Ticket.RESOLVED_STATUS,
        )
        self.assertEqual(
            self.reload().resolution_breached_at, reopened.resolution_due_at
        )

    def test_private_completion_does_not_forge_response_and_stops_waiting(self):
        due = self.tracker.response_due_at
        at = due + timedelta(minutes=1)
        self.event(at=at, status=Ticket.RESOLVED_STATUS, public=False)
        self.assertIsNone(self.tracker.first_response_at)
        self.assertEqual(self.tracker.response_wait_ended_at, at)
        self.assertEqual(self.tracker.response_breached_at, due)
        self.event(
            at=at + timedelta(hours=1), status=Ticket.REOPENED_STATUS, kind="system"
        )
        self.event(at=at + timedelta(hours=2))
        self.assertIsNone(self.tracker.first_response_at)

    def test_terminal_without_reply_before_due_stops_response_breach_scan(self):
        at = self.started + timedelta(minutes=5)
        self.event(at=at, status=Ticket.CLOSED_STATUS, kind="system")
        refresh_breaches(at=self.started + timedelta(days=5))
        self.reload()
        self.assertIsNone(self.tracker.first_response_at)
        self.assertIsNone(self.tracker.response_breached_at)
        self.assertEqual(self.tracker.response_wait_ended_at, at)

    def test_closing_resolved_cycle_does_not_recomplete_or_create_cycle(self):
        at = self.started + timedelta(minutes=10)
        self.event(at=at, status=Ticket.RESOLVED_STATUS)
        self.event(
            at=at + timedelta(hours=2), status=Ticket.CLOSED_STATUS, kind="system"
        )
        cycle = self.reload()
        self.assertEqual(cycle.completed_at, at)
        self.assertEqual(cycle.completion_kind, "resolved")
        self.assertEqual(self.tracker.cycles.count(), 1)

    def test_real_reopen_creates_new_snapshot_and_preserves_old_breach(self):
        old = self.reload()
        due = old.resolution_due_at
        self.event(at=due + timedelta(hours=1), status=Ticket.RESOLVED_STATUS)
        first_response = self.tracker.first_response_at
        self.ticket.priority = 1
        self.ticket.save()
        at = due + timedelta(hours=2)
        self.event(at=at, status=Ticket.OPEN_STATUS, kind="system")
        current = self.reload()
        old.refresh_from_db()
        self.assertEqual(current.number, 2)
        self.assertEqual(current.started_at, at)
        self.assertEqual(current.resolution_due_at - at, timedelta(hours=4))
        self.assertEqual(old.resolution_breached_at, due)
        self.assertEqual(self.tracker.first_response_at, first_response)
        self.event(
            at=at + timedelta(hours=1), status=Ticket.REOPENED_STATUS, kind="system"
        )
        self.assertEqual(self.tracker.cycles.count(), 2)
        self.assertEqual(self.reload().resolution_due_at, current.resolution_due_at)

    def test_hold_assignment_and_manual_due_date_do_not_restart_clocks(self):
        before = (self.tracker.response_due_at, self.reload().resolution_due_at)
        set_ticket_hold(self.ticket, self.worker, True, "Waiting for spare")
        self.ticket.refresh_from_db()
        update_ticket(
            self.worker,
            self.ticket,
            owner=self.worker.pk,
            public=False,
            comment="",
            due_date=self.started + timedelta(days=9),
        )
        self.reload()
        self.assertEqual(
            (self.tracker.response_due_at, self.reload().resolution_due_at), before
        )
        refresh_breaches(at=before[1] + timedelta(seconds=1))
        self.assertIsNotNone(self.reload().resolution_breached_at)

    def test_history_edit_copy_and_followup_deletion_do_not_rewrite_response_fact(self):
        first = self.event(at=self.started + timedelta(minutes=1))
        recorded = self.tracker.first_response_at
        first.comment = "Corrected wording"
        first.public = False
        first.save()
        self.reload()
        self.assertEqual(self.tracker.first_response_at, recorded)
        destination = Ticket.objects.create(
            title="Destination", queue=self.queue, submitter=self.owner
        )
        copied = copy_followup(
            first,
            destination,
            self.worker,
            title="Copied",
            comment="Copied diagnosis",
            public=True,
        )
        self.assertIsNone(TicketSLA.objects.get(ticket=destination).first_response_at)
        self.assertIsNotNone(copied.pk)
        first.delete()
        self.reload()
        self.assertEqual(self.tracker.first_response_at, recorded)
        self.assertIsNone(self.tracker.first_response_followup_id)

    def test_duplicate_completes_cycle_as_duplicate_without_forging_resolution(self):
        self.event(
            at=self.started + timedelta(minutes=1),
            status=Ticket.DUPLICATE_STATUS,
            kind="system",
        )
        self.assertEqual(self.reload().completion_kind, "duplicate")
        self.assertIsNone(self.tracker.first_response_at)

    def test_existing_untracked_ticket_waits_for_real_reopen_then_has_no_fake_response(
        self,
    ):
        TicketSLA.objects.filter(ticket=self.ticket).delete()
        self.ticket.title = "Legacy edited title"
        self.ticket.save()
        self.assertFalse(TicketSLA.objects.filter(ticket=self.ticket).exists())
        self.ticket.status = Ticket.CLOSED_STATUS
        self.ticket.save()
        self.assertFalse(TicketSLA.objects.filter(ticket=self.ticket).exists())
        self.ticket.status = Ticket.REOPENED_STATUS
        self.ticket.save()
        tracker = TicketSLA.objects.get(ticket=self.ticket)
        self.assertFalse(tracker.response_applicable)
        self.assertIsNone(tracker.first_response_at)
        self.assertEqual(tracker.cycles.count(), 1)

    def test_missing_policy_falls_back_without_resetting_existing_clock(self):
        original = self.tracker.response_due_at
        SlaPolicy.objects.filter(priority=1).delete()
        new = Ticket.objects.create(
            title="Missing policy fallback", queue=self.queue, priority=1
        )
        tracker = TicketSLA.objects.get(ticket=new)
        self.assertEqual(
            tracker.response_due_at - tracker.started_at, timedelta(minutes=15)
        )
        self.assertEqual(
            tracker.cycles.get().resolution_due_at - tracker.started_at,
            timedelta(hours=4),
        )
        self.reload()
        self.assertEqual(self.tracker.response_due_at, original)

    def test_failed_core_update_restores_signal_context_for_the_next_save(self):
        from itservice.sla_events import ticket_sync_deferred

        with (
            patch(
                "itservice.sla.record_update",
                side_effect=RuntimeError("SLA storage failed"),
            ),
            self.assertRaises(RuntimeError),
        ):
            update_ticket(
                self.worker,
                self.ticket,
                comment="Repair completed",
                public=True,
                new_status=Ticket.RESOLVED_STATUS,
            )
        self.assertFalse(ticket_sync_deferred(self.ticket.pk))
        self.ticket.refresh_from_db()
        self.ticket.status = Ticket.CLOSED_STATUS
        self.ticket.save()
        self.assertIsNotNone(self.reload().completed_at)
        self.assertEqual(self.tracker.observed_status, Ticket.CLOSED_STATUS)

    def test_reply_sla_write_rolls_back_with_its_enclosing_transaction(self):
        with self.assertRaises(RuntimeError), transaction.atomic():
            self.event(at=self.started + timedelta(minutes=2))
            raise RuntimeError("Later business save failed")
        self.reload()
        self.assertIsNone(self.tracker.first_response_at)
        self.assertFalse(self.ticket.followup_set.exists())


@override_settings(HELPDESK_VIEW_A_TICKET_PUBLIC=True)
class SlaEntrypointTests(TestCase):
    fixtures = ("emailtemplate.json",)

    def setUp(self):
        User = get_user_model()
        self.owner = User.objects.create_user(
            username="requester", email="requester@example.com"
        )
        self.worker = User.objects.create_user(
            username="worker", is_staff=True, email="worker@example.com"
        )
        self.queue = Queue.objects.create(
            title="Support", slug="sla-routes", allow_public_submission=True
        )
        self.ticket = Ticket.objects.create(
            title="SLA route",
            queue=self.queue,
            submitter=self.owner,
            submitter_email=self.owner.email,
        )
        self.client.force_login(self.worker)

    def tracker(self):
        return TicketSLA.objects.get(ticket=self.ticket)

    def test_web_creation_on_behalf_does_not_count_initial_description_as_response(
        self,
    ):
        response = self.client.post(
            reverse("helpdesk:submit"),
            {
                "title": "Created for requester",
                "queue": self.queue.pk,
                "body": "Initial staff-entered description",
                "submitter_email": self.owner.email,
                "priority": 3,
                "requester": self.owner.pk,
            },
        )
        self.assertEqual(response.status_code, 302, response.content)
        created = Ticket.objects.get(title="Created for requester")
        self.assertEqual(created.created_by_id, self.worker.pk)
        self.assertIsNone(TicketSLA.objects.get(ticket=created).first_response_at)

    def test_staff_taking_unassigned_ticket_does_not_count_automatic_comment_as_reply(
        self,
    ):
        response = self.client.post(
            reverse("helpdesk:take", args=[self.ticket.pk]), {"expected_owner": 0}
        )
        self.assertEqual(response.status_code, 302, response.content)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.assigned_to_id, self.worker.pk)
        self.assertIsNone(self.tracker().first_response_at)

    def test_core_private_note_then_human_public_reply_sets_first_response(self):
        update_ticket(
            self.worker, self.ticket, public=False, comment="Internal diagnosis"
        )
        self.assertIsNone(self.tracker().first_response_at)
        self.ticket.refresh_from_db()
        reply = update_ticket(
            self.worker,
            self.ticket,
            public=True,
            comment="We are diagnosing your laptop",
        )
        self.assertEqual(self.tracker().first_response_followup_id, reply.pk)
        self.assertEqual(self.tracker().first_response_at, reply.date)

    def test_web_reply_and_submitter_reopen_preserve_first_response_and_start_new_cycle(
        self,
    ):
        response = self.client.post(
            reverse("helpdesk:update", args=[self.ticket.pk]),
            {
                "title": self.ticket.title,
                "queue": self.queue.pk,
                "priority": 3,
                "new_status": Ticket.RESOLVED_STATUS,
                "comment": "Replaced faulty adapter and verified",
                "public": "1",
            },
        )
        self.assertEqual(response.status_code, 302, response.content)
        before = self.tracker()
        self.assertIsNotNone(before.first_response_at)
        self.assertIsNotNone(before.cycles.get(number=1).completed_at)
        self.client.force_login(self.owner)
        response = self.client.post(
            reverse("helpdesk:submitter_reopen", args=[self.ticket.pk]),
            {
                "reason": "The problem recurred",
                "expected_status": Ticket.RESOLVED_STATUS,
            },
        )
        self.assertEqual(response.status_code, 302, response.content)
        after = self.tracker()
        self.assertEqual(after.first_response_at, before.first_response_at)
        self.assertEqual(after.cycles.count(), 2)

    def test_api_followup_human_public_reply_is_tracked_but_ticket_patch_is_not_reply(
        self,
    ):
        response = self.client.patch(
            f"/api/tickets/{self.ticket.pk}/",
            {"title": "Metadata correction"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIsNone(self.tracker().first_response_at)
        response = self.client.post(
            "/api/followups/",
            {
                "ticket": self.ticket.pk,
                "comment": "We will repair it today",
                "public": True,
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(
            self.tracker().first_response_followup_id, response.json()["id"]
        )

    def mail_reply(self, **headers):
        message = EmailMessage()
        message["To"] = "support@example.com"
        message["Message-Id"] = f"<sla-{self.ticket.followup_set.count()}@example.com>"
        for name, value in headers.items():
            message[name] = value
        payload = {
            "body": "Still broken",
            "full_body": "Still broken",
            "subject": f"[sla-routes-{self.ticket.pk}] SLA route",
            "queue": self.queue,
            "sender_email": self.worker.email,
            "priority": 3,
        }
        create_object_from_email_message(
            message=message,
            ticket_id=self.ticket.pk,
            payload=payload,
            files=[],
            logger=logging.getLogger("helpdesk"),
        )
        self.ticket.refresh_from_db()

    def test_mail_true_reopen_creates_one_cycle_but_reopened_mail_does_not_extend_it(
        self,
    ):
        self.ticket.status = Ticket.CLOSED_STATUS
        self.ticket.save()
        self.mail_reply()
        tracker = self.tracker()
        self.assertEqual(self.ticket.status, Ticket.REOPENED_STATUS)
        self.assertEqual(tracker.cycles.count(), 2)
        deadline = tracker.cycles.get(number=2).resolution_due_at
        self.mail_reply()
        self.assertEqual(self.tracker().cycles.count(), 2)
        self.assertEqual(
            self.tracker().cycles.get(number=2).resolution_due_at, deadline
        )
        self.assertIsNone(self.tracker().first_response_at)

    def test_mail_autoreply_and_resolved_reply_keep_original_status_and_cycle_count(
        self,
    ):
        self.ticket.status = Ticket.CLOSED_STATUS
        self.ticket.save()
        self.mail_reply(**{"Auto-Submitted": "auto-replied"})
        self.assertEqual(self.ticket.status, Ticket.CLOSED_STATUS)
        self.assertEqual(self.tracker().cycles.count(), 1)
        self.ticket.status = Ticket.RESOLVED_STATUS
        self.ticket.save()
        self.mail_reply()
        self.assertEqual(self.ticket.status, Ticket.RESOLVED_STATUS)
        self.assertEqual(self.tracker().cycles.count(), 1)
        self.assertIsNone(self.tracker().first_response_at)

    def test_later_historical_visibility_edit_does_not_backfill_first_response(self):
        followup = update_ticket(
            self.worker, self.ticket, public=False, comment="Internal before correction"
        )
        response = self.client.post(
            reverse("helpdesk:followup_edit", args=[self.ticket.pk, followup.pk]),
            {
                "ticket": self.ticket.pk,
                "title": "Corrected",
                "comment": "Now public wording",
                "public": "1",
                "new_status": "",
                "time_spent": "",
            },
        )
        self.assertEqual(response.status_code, 302, response.content)
        self.assertIsNone(self.tracker().first_response_at)
