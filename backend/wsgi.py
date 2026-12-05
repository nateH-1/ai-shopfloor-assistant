"""Production WSGI entry point, loaded inside the single Gunicorn worker.

Do not use Gunicorn's --preload: the cleanup thread must start in the worker.
Keep one worker because conversation memory and document locks are process-local.
"""

import app as backend

backend._initialize_sqlite()
backend._init_store()  # Best-effort, as in the existing Docker startup.
backend._start_guest_cleanup()

app = backend.app
