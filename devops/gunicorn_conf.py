"""固定资源上限、标准输出日志；访问日志不记录查询串和Cookie。"""

import os

bind = "0.0.0.0:8000"
workers = int(os.environ.get("WEB_WORKERS", "2"))
worker_class = "gthread"
threads = int(os.environ.get("WEB_THREADS", "2"))
timeout = 60
graceful_timeout = 30
max_requests = 2000
max_requests_jitter = 200
accesslog = "-"
errorlog = "-"
access_log_format = "%(m)s %({itservice_log_path}e)s %(s)s %(L)s"
forwarded_allow_ips = "127.0.0.1"
