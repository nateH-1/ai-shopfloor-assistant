"""Initialize the local stores once in the Docker backend worker."""

from app import _init_store, _initialize_sqlite, _start_guest_cleanup, app

_initialize_sqlite()
_init_store()
_start_guest_cleanup()
