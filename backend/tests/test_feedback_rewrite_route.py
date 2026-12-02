"""Verify the real Flask rewrite wiring stays outside normal conversation state."""
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

import app as backend
from feedback import FeedbackStore


@pytest.fixture
def login(monkeypatch, tmp_path):
    monkeypatch.setattr(backend, "USERS_DB_PATH", tmp_path / "users.db")
    backend._create_roles_table()
    backend._create_users_table()
    backend._create_tab_sessions_table()
    backend._create_app_settings_table()
    with backend.database_connection() as conn:
        conn.execute("""
            INSERT INTO users (id, username, full_name, password_hash, role_id, verification_status)
            VALUES ('alice', 'alice', 'Alice', ?,
                    (SELECT id FROM roles WHERE name = 'Worker'), 'VERIFIED')
        """, (backend.password_hasher.hash("test-password"),))
    client = backend.app.test_client()
    headers = {"X-Tab-ID": str(uuid4())}
    assert client.post("/users/session").status_code == 204
    assert client.post("/users/login", headers=headers, json={
        "username": "alice", "password": "test-password",
    }).status_code == 200
    return client, headers


def test_feedback_ownership_follows_account_and_isolates_guest_logins(login, monkeypatch, tmp_path):
    original, original_headers = login
    store = FeedbackStore(tmp_path / "feedback.sqlite3")
    store._collection = MagicMock()
    store._collection.get.return_value = {"ids": [], "metadatas": []}
    monkeypatch.setitem(backend.app.extensions, "feedback_store", store)
    mid = store.prepare_answer("account:alice", "Question", {"reply": "Answer"}, "test-model")
    url = f"/api/feedback/{mid}"
    assert original.get(url, headers=original_headers).status_code == 200

    second = backend.app.test_client()
    second_headers = {"X-Tab-ID": str(uuid4())}
    assert second.post("/users/session").status_code == 204
    assert second.post("/users/login", headers=second_headers, json={
        "username": "alice", "password": "test-password",
    }).status_code == 200
    assert second.get(url, headers=second_headers).status_code == 200

    with backend.database_connection() as conn:
        conn.execute("INSERT INTO users (id, username, full_name, password_hash, role_id, verification_status) "
                     "SELECT 'bob', 'bob', 'Bob', password_hash, role_id, verification_status "
                     "FROM users WHERE id = 'alice'")
    assert original.post("/users/login", headers=original_headers, json={
        "username": "bob", "password": "test-password",
    }).status_code == 200
    assert original.get(url, headers=original_headers).status_code == 404

    guests = [{"X-Tab-ID": str(uuid4())} for _ in range(2)]
    for headers in guests:
        assert original.post("/users/register", headers=headers, json={"role": "Guest"}).status_code in (200, 201)
    with backend.database_connection() as conn:
        guest = conn.execute("SELECT login_id FROM tab_sessions WHERE tab_id = ?", (guests[0]["X-Tab-ID"],)).fetchone()
    guest_mid = store.prepare_answer(f"guest:{guest['login_id']}", "Question", {"reply": "Answer"}, "test-model")
    assert original.get(f"/api/feedback/{guest_mid}", headers=guests[0]).status_code == 200
    assert original.get(f"/api/feedback/{guest_mid}", headers=guests[1]).status_code == 404


def test_rewrite_route_uses_snapshot_without_mutating_chat_session(monkeypatch, login):
    client, headers = login
    snapshot = {"question": "Original question", "answer": "Original answer"}
    feedback = {"vote": "not_helpful", "reason": "unclear", "comment": "Number the steps"}
    store = MagicMock()
    store.rewrite_input.return_value = (snapshot, feedback)
    store.prepare_answer.return_value = str(uuid4())
    monkeypatch.setitem(backend.app.extensions, "feedback_store", store)
    collection, llm = MagicMock(), MagicMock()
    monkeypatch.setattr(backend, "collection", collection)
    monkeypatch.setattr(backend, "llm", llm)
    sessions = {"newer": {"memory": "newer conversation"}}
    monkeypatch.setattr(backend, "conversation_sessions", sessions)
    owner, mid = "account:alice", str(uuid4())
    with patch("feedback_rewrite.rewrite_answer", return_value=("Rewritten", [])) as rewrite, \
         patch.object(backend, "answer_question") as chat_pipeline:
        response = client.post(f"/api/feedback/{mid}", headers=headers)
    assert response.status_code == 200
    assert response.get_json()["reply"] == "Rewritten"
    store.rewrite_input.assert_called_once_with(mid, owner)
    rewrite.assert_called_once_with(snapshot, feedback, collection, llm, backend._get_keyword_index)
    chat_pipeline.assert_not_called()
    assert backend.conversation_sessions == {"newer": {"memory": "newer conversation"}}
    store.prepare_answer.assert_called_once()
    assert store.prepare_answer.call_args.args[1] == "Original question"


@pytest.mark.parametrize("method", ["GET", "PUT", "DELETE", "POST"])
def test_expired_login_cannot_access_feedback(monkeypatch, login, method):
    client, headers = login
    with backend.database_connection() as conn:
        conn.execute("UPDATE tab_sessions SET expires_at = 0")
    store = MagicMock()
    monkeypatch.setitem(backend.app.extensions, "feedback_store", store)
    response = client.open(f"/api/feedback/{uuid4()}", method=method, headers=headers)
    assert response.status_code == 401
    assert not store.mock_calls
