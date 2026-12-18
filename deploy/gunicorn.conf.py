import os

bind = "0.0.0.0:8000"
workers = int(os.getenv("GUNICORN_WORKERS", "2"))
timeout = 60
graceful_timeout = 30
accesslog = "-"
errorlog = "-"
capture_output = True
pidfile = "/tmp/gunicorn.pid"
# Only the Compose network can reach Gunicorn. Nginx replaces this header.
forwarded_allow_ips = "*"
