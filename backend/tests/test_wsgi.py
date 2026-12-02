"""The production server must initialize storage and cleanup before requests."""

import runpy
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.mark.parametrize("store_ready", [True, False])
def test_wsgi_initializes_before_exposing_app(monkeypatch, store_ready):
    calls = []
    application = object()

    def initialize_store():
        calls.append("store")
        return store_ready, "Store status"

    backend = SimpleNamespace(
        app=application,
        _initialize_sqlite=lambda: calls.append("database"),
        _init_store=initialize_store,
        _start_guest_cleanup=lambda: calls.append("cleanup"),
    )
    monkeypatch.setitem(sys.modules, "app", backend)

    module = runpy.run_path(str(Path(__file__).resolve().parents[1] / "wsgi.py"))

    assert calls == ["database", "store", "cleanup"]
    assert module["app"] is application
