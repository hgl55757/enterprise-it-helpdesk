import django.dispatch

# 为各类 TicketForm 创建信号。
new_ticket_done = django.dispatch.Signal()

# 为工单更新视图创建信号。
update_ticket_done = django.dispatch.Signal()
