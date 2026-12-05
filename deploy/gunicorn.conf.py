"""One process keeps native process/locks and progress registry consistent."""
import os

bind = f"0.0.0.0:{int(os.environ.get('PORT', '10000'))}"
workers = 1
worker_class = 'gthread'
threads = 4
timeout = 1800
graceful_timeout = 30
keepalive = 5
accesslog = '-'
errorlog = '-'
capture_output = True
# Default access log does not contain Authorization headers or request bodies.
preload_app = False
