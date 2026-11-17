SLA timing and resolution cycles
================================

This enterprise extension uses natural elapsed time. Priorities 1 through 5
have response/resolution limits of 15 minutes/4 hours, 30 minutes/8 hours,
2 hours/24 hours, 4 hours/72 hours, and 8 hours/120 hours respectively.
Administrators can edit the five policies under the enterprise admin app.
Policies are snapshotted; edits and in-flight priority changes do not rewrite
existing deadlines. A genuinely reopened resolution cycle uses a new snapshot.

A response is a nonblank, authenticated helpdesk worker's public reply to
another requester's ticket. Creation descriptions, self-replies, private
notes, claims, automatic closure/reopening text, historical edits, copied
records, and imported email do not count. A public resolution reply can both
record the first response and complete the resolution cycle. Ticket API
resolution field edits are not public reply events; use the follow-up API
with public=true to record an authenticated public reply.

Terminal states complete a cycle; entering an active state again starts a new
one. Resolved-to-closed does not start another cycle. Already-reopened mail
and ordinary active-state changes do not extend deadlines. First response is
measured once per ticket and stops waiting at the first terminal state. A
missing response is retained as missing; reopening never invents one.
Holds, queue transfers and handler changes do not reset or pause SLA time.
An event exactly at its deadline passes; an event later than its deadline
breaches. Late completion records a breach even if scanning has not run.

Migrations and legacy tickets
----------------------------

Run migrations before starting the updated application::

    python manage.py migrate

Migration itservice.0002_sla_tracking creates three tables and seeds five
policies. It does not infer past responses or backfill existing tickets.
An old ticket first genuinely reopened after activation starts a legacy
resolution cycle with first response marked not applicable.

Staff ticket details show read-only timing and up to 20 recent resolution
cycles; all history is retained. The panel displays the configured current
time zone explicitly. SLA history is read-only in the admin and does not
appear in the employee ticket page or existing public API response fields.

Scanning
--------

The synchronous command persists breach facts and sends no notifications::

    python manage.py refresh_sla

Repeated execution does not duplicate breach facts. Optional --at ISO_TIME
is intended for controlled replay and writes permanent breach facts; do not
use a future date against live data merely to preview the display. Page reads
show live overdue state without persisting it. Celery/Redis scheduling remains the next implementation step. The separate
reminder outbox and retry foundation described below are now available;
refresh_sla itself still sends nothing.

Important implementation details
--------------------------------

TicketSLA stores first-response facts. SlaCycle stores resolution history.
Policies and timing snapshots remain independent of the existing due_date
and escalation rules. A ContextVar scopes a controlled ticket event so that
intermediate FollowUp/ModelForm saves cannot prematurely end response waiting.
The explicit event uses the original rendered reply and FollowUp.date;
finally restores the signal context. Ticket.save and core updates wrap SLA
writes in the same database transaction.

Bulk queryset updates and raw SQL bypass model signals; use normal business
entry points. Application read-only fields are not an immutable audit ledger.
PostgreSQL reminder claiming now has a real concurrent regression; broader
production concurrency and deployment still require verification.

Validation
----------

Run all tests or the SLA test groups::

    python -X utf8 quicktest.py tests.test_sla tests.test_sla_ui_transactions -v 2

The initial SLA batch adds 34 tests; the full suite has 732 tests, with 730
passing and 2 skipped. Tests use a separate temporary database.


Reminder outbox (synchronous foundation)
---------------------------------------

SlaReminder is unique once per ticket response and once per resolution cycle.
A conditional claim prevents two dispatchers from taking the same pending
record. Before sending, the current response/cycle is checked again. Completed
work is skipped. Failures store the next retry time and stop after five
automatic attempts (60/120/240/480-second backoff). Manual requeue preserves
the cumulative attempt count. Result writes match the claim's attempt number.

The following command generates records but sends nothing unless --send is
explicitly provided::

    python manage.py process_sla_reminders
    python manage.py process_sla_reminders --send

Current demo mail uses the console backend. Accepted does not mean delivered
to a real inbox. Missing recipients and backend failures are visible failures.
Recipients are the current valid staff handler plus the explicit tuple setting
ITSERVICE_SLA_MANAGER_EMAILS; requester addresses and ordinary queue CC are
not escalation recipients. The demo reads this setting from a comma-separated
environment variable. Messages contain ticket metadata, not internal comments
or secret keys.

Sending happens outside database transactions. A crash after SMTP accepts a
message can leave an uncertain sending record; the superuser must verify the
outcome before marking it failed and requeueing. Such records are not blindly
redelivered. Database uniqueness does not promise exactly-once SMTP delivery.

Migration itservice.0003_sla_reminders adds the outbox without generating live
messages. Twelve new regressions bring the suite to 771 tests (769 pass,
2 skip). This is the historical synchronous foundation count. Celery/Redis scheduling
is now integrated through explicit runtime settings; see the Docker section below.


Docker runtime and migration rehearsal
--------------------------------------

See devops/README.md for reproducible startup and migration instructions.
Compose runs PostgreSQL, Redis, web and worker; beat is an opt-in profile.
Default SQLite settings remain unchanged. Runtime mail is console-only and
ITSERVICE_SLA_AUTOMATION_ENABLED defaults to false until final data cutover.

A separate proof database and queue verified real worker delivery, reminder
deduplication, failed-recipient retry and periodic beat scheduling. Rehearsal
validated 32 model digests and 3 media files. This is a development environment,
not a production deployment or proof of real inbox delivery. Final cutover
requires pausing old SQLite writes and taking a fresh consistent backup.

PostgreSQL select_for_update explicitly locks the target table only, avoiding
nullable joined-row locking. A two-thread PostgreSQL test verifies one claimant.
Raw fixture imports do not generate duplicate default UserSettings.

On 2026-11-17 the user approved pausing old SQLite writes. A fresh consistent
backup was restored into a new PostgreSQL database, with the same 32-model
and media verification. The local primary entry is now port 8001; worker and
one beat are enabled. SQLite is retained as history, not a second writable
primary. A first pg_dump archive is readable; full restore rehearsal remains
part of the deployment stage. Mail is still console-only.
