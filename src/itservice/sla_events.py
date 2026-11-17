"""同一受控动作的多次模型保存，不重复推断SLA事件。"""

from contextvars import ContextVar
from functools import wraps

_deferred_ticket_ids = ContextVar("sla_deferred_ticket_ids", default=frozenset())


def ticket_sync_deferred(ticket_id):
    return ticket_id in _deferred_ticket_ids.get()


def defer_ticket_sla(function):
    @wraps(function)
    def wrapped(user, ticket, *args, **kwargs):
        token = _deferred_ticket_ids.set(_deferred_ticket_ids.get() | {ticket.pk})
        try:
            return function(user, ticket, *args, **kwargs)
        finally:
            _deferred_ticket_ids.reset(token)

    return wrapped
