API
===

A REST API (built with ``djangorestframework``) is available in order to list, create, update and delete tickets from
other tools thanks to HTTP requests.

You must be authenticated to access the API, the URL endpoint is ``/api/tickets/``.
You can configure how you wish to authenticate to the API by customizing the ``DEFAULT_AUTHENTICATION_CLASSES`` key
in the ``REST_FRAMEWORK`` setting (more information on this page : https://www.django-rest-framework.org/api-guide/authentication/)

GET
---

Accessing the endpoint ``/api/tickets/`` with a **GET** request will return you the complete list of tickets with their
followups and their attachment files.

Accessing the endpoint ``/api/tickets/<ticket-id>`` with a **GET** request will return you the data of the ticket you
provided the ID.

POST
----

Accessing the endpoint ``/api/tickets/`` with a **POST** request will let you create a new tickets.
You need to provide a JSON body with the following data

``queue``
    ID of the queue

``title``
    The title (subject) of the ticket

``description``
    The description of the ticket

``resolution``
    An optional text for the resolution of the ticket

``submitter_email``
    The email of the ticket submitter

``assigned_to``
    ID of the ticket's assigned user

``status``
    Integer corresponding to the status (OPEN=1, REOPENED=2, RESOLVED=3, CLOSED=4, DUPLICATE=5). It is OPEN by default.

``on_hold``
    Boolean to indicates if the ticket is on hold

``priority``
    Integer corresponding to different degrees of priority 1 to 5 (1 is Critical and 5 is Very Low)

``due_date``
    Date representation for when the ticket is due

``merged_to``
  ID of the ticket to which it is merged

.. note::
     ``status`` will automatically be set to OPEN. Also, some fields are not configurable during creation
     ``resolution``, ``on_hold`` and ``merged_to``.
     Moreover, if you created custom fields, you can add them into the body with the key ``custom_<custom-field-slug>``.

Here is an example of a cURL request to create a ticket (using Basic authentication) ::

    curl --location --request POST 'http://127.0.0.1:8000/api/tickets/' \
    --header 'Authorization: Basic YWRtaW46YWRtaW4=' \
    --header 'Content-Type: application/json' \
    --data-raw '{"queue": 1, "title": "Test Ticket API", "description": "Test create ticket from API", "submitter_email": "test@mail.com", "priority": 4}'

Note that you can attach one file as attachment but in this case, you cannot use JSON for the request content type.
Here is an example with form-data (curl default) ::

    curl --location --request POST 'http://127.0.0.1:8000/api/tickets/' \
    --header 'Authorization: Basic YWRtaW46YWRtaW4=' \
    --form 'queue="1"' \
    --form 'title="Test Ticket API with attachment"' \
    --form 'description="Test create ticket from API avec attachment"' \
    --form 'submitter_email="test@mail.com"' \
    --form 'priority="2"' \
    --form 'attachment=@"/C:/Users/benbb96/Documents/file.txt"'

----

Accessing the endpoint ``/api/followups/`` with a **POST** request will let you create a new followup on a ticket.

This time, you can attach multiple files thanks to the ``attachments`` field. Here is an example ::

    curl --location --request POST 'http://127.0.0.1:8000/api/followups/' \
    --header 'Authorization: Basic YWRtaW46YWRtaW4=' \
    --form 'ticket="44"' \
    --form 'title="Test ticket answer"' \
    --form 'comment="This answer contains multiple files as attachment."' \
    --form 'attachments=@"/C:/Users/benbb96/Documents/doc.pdf"' \
    --form 'attachments=@"/C:/Users/benbb96/Documents/image.png"'

----

Accessing the endpoint ``/api/users/`` with a **POST** request will let you create a new user.

This endpoint asks for more than the staff flag the other endpoints require: the authenticated account must also
hold the ``add`` permission on the user model (``auth.add_user``, unless the project defines its own
``AUTH_USER_MODEL``), the same permission the admin site requires to reach ``/admin/auth/user/add/``. A staff
account without it gets a ``403``.

The submitted password goes through the ``AUTH_PASSWORD_VALIDATORS`` configured for the project, so one that the
signup and password change forms would reject is rejected here too, with a ``400`` naming the ``password`` field.

You need to provide a JSON body with the following data :

- ``first_name``: first name
- ``last_name``: last name
- ``username``: username
- ``email``: user email
- ``password``: user password

PUT
---

Accessing the endpoint ``/api/tickets/<ticket-id>`` with a **PUT** request will let you update the data of the ticket
you provided the ID.

You must include all fields in the JSON body.

PATCH
-----

Accessing the endpoint ``/api/tickets/<ticket-id>`` with a **PATCH** request will let you do a partial update of the
data of the ticket you provided the ID.

You can include only the fields you need to update in the JSON body.

DELETE
------

Accessing the endpoint ``/api/tickets/<ticket-id>`` with a **DELETE** request will let you delete the ticket you
provided the ID.


Enterprise extension in this repository
---------------------------------------

Ticket creation also accepts optional ``requester`` (an active user ID for
staff-assisted reporting) and ``asset`` (an asset ID reportable by that requester).
The caller remains the recorded ``created_by`` user. ``requester_department``
is populated from the requester's business profile at creation; both origin
fields are read-only. ``requester`` is a write-only input, not an email lookup.
Normal ticket permissions still apply. The update API does not permit changing
the existing requester or asset; these corrections require a separately audited
workflow. Existing notification email and secret-link behavior remains intact.


Workflow actions in this repository
------------------------------------

A ticket PATCH that directly assigns another handler's ticket to the caller
requires write-only ``handoff_reason`` (nonblank) and ``expected_owner`` (the
previous handler ID). A stale handler returns HTTP 409. Ordinary reassignment
to third parties and clearing the handler retain their existing behavior.
These write-only fields are not top-level response fields; the authorized
staff audit record contains the reason. API assignment/status audit records
are internal by default; explicit ``resolution`` updates retain their field
semantics. Internal handoff reasons are excluded from the new submitter
notification comment context, without changing the existing global email
configuration.

Status writes validate that the status value exists and that unfinished
dependencies do not block an actual transition into resolved or closed.
Display-only FLOW choices have not been converted into a new universal hard
restriction. State/handler updates create follow-up audit records; historical
follow-up edits remain distinct from changing the ticket's current state.

The session-authenticated browser endpoint ``POST /tickets/<id>/reopen/``
requires the actual account submitter, a nonblank ``reason``, ``expected_status``
and CSRF protection. It accepts resolved or closed tickets, reopens them,
retains the previous solution and clears an ineligible handler. Email/secret
links do not grant this account-only action. A stale status returns HTTP 409;
invalid input returns a form error. No migration is required for these actions.


Resolution explanations and historical metadata
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
An actual transition into resolved requires a nonblank explanation in this
request: ``resolution`` for ticket updates, ``comment`` for follow-up creation.
An old solution does not satisfy this requirement. Private explanations remain
private; same-state comments and direct closure retain their previous behavior.
Kanban accepts ``resolution`` (or ``comment``) and stores it as an internal note.

When updating an existing follow-up, ``new_status``, ``user``, ``date`` and
``message_id`` are read-only. Body and visibility corrections remain available.
Historical status is not a command to change the current ticket state. The
admin exposes historical metadata and ticket status as read-only; use the
ticket workflow to change current status. These are application-level controls,
not an immutable database audit ledger.


Queue transfers and holds
~~~~~~~~~~~~~~~~~~~~~~~~~
For an existing ticket, changing ``queue`` requires actual access to the target
queue and a nonblank write-only ``queue_change_reason``. Public submission
permission alone is insufficient. Keeping the current queue is allowed for a
handler with access to this ticket only. The handler is retained unless an
explicit valid assignment is supplied. Transfer reasons and queue changes
are recorded separately as internal follow-ups, not in public comments or
notification text; their time spent is zero to avoid counting an action twice.
Creation continues to accept queues allowing public submission.

Changing ``on_hold`` from false to true requires an open or reopened final
status and a nonblank write-only ``hold_reason``. Resuming an existing hold
needs no reason and can clear a legacy terminal-state hold. Both operations
are audited internally and repeated requests do not create another hold
record. Holding does not implement an SLA pause. The browser hold/unhold
routes accept CSRF-protected POST only.

The admin's ticket queue, status and hold flag are read-only. Create tickets
through the normal business form or API, which record their origin.
