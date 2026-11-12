class IgnoreTicketException(Exception):
    """
    收到被忽略发件人的邮件时抛出。
    """


class DeleteIgnoredTicketException(Exception):
    """
    收到被忽略发件人的邮件，且规则要求从收件箱删除该邮件时抛出。
    """
