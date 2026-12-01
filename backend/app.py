"""
Kuldeep RAG Chatbot — Flask Backend
=====================================
RAG pipeline powered by ChromaDB + LangChain + Ollama.

Endpoints
---------
POST   /chat                         — Main chat (used by Next.js proxy)
GET    /api/documents                — List uploaded documents
POST   /api/documents/upload         — Upload + ingest a document
DELETE /api/documents/<filename>     — Delete a document + its vectors
POST   /api/clear                    — Clear conversation history for a session
GET    /api/health                   — Health check
POST   /api/transcribe               — Local-only speech-to-text
"""

import os
import json
import time
import traceback
import secrets
import atexit
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path
from threading import Event, RLock, Thread

from flask import Flask, request, jsonify, g, session
from feedback import register_feedback
from local_stt import register_transcription
from flask_cors import CORS
from werkzeug.utils import secure_filename
from dotenv import load_dotenv

import chromadb

from langchain_ollama import ChatOllama
from langchain_openai import ChatOpenAI

from rag.config import (
    KNOWLEDGE_BASE_DIR,
    CHROMA_DB_DIR,
    DOCUMENTS_JSON,
    MAX_UPLOAD_MB,
    ALLOWED_EXTENSIONS,
    SESSION_TTL_SECONDS,
    GUEST_DOCUMENT_TTL_SECONDS,
    GUEST_CLEANUP_INTERVAL_SECONDS,
)

from rag.context import _dedup_chunks

from rag.resources import (
    _create_collection,
    _create_guard_llm,
    _create_llm,
    _llm_settings,
    _ollama_status,
)

from rag.ingestion import _ingest_file

from rag.keyword import _build_keyword_index

from rag.pipeline import answer_question

import sqlite3
import uuid
from contextlib import contextmanager
from pwdlib import PasswordHash

load_dotenv()

KNOWLEDGE_BASE_DIR.mkdir(exist_ok=True)

USERS_DB_PATH = Path(__file__).resolve().parent / "users_database" / "data.db"
password_hasher = PasswordHash.recommended()

# ── Flask app ─────────────────────────────────────────────────────────────────
app = Flask(__name__)
app.config.update(
    SECRET_KEY=os.getenv("FLASK_SECRET_KEY") or secrets.token_hex(32),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.getenv("SESSION_COOKIE_SECURE", "false").lower() == "true",
    AUTH_SESSION_TTL_SECONDS=int(os.getenv("AUTH_SESSION_TTL_SECONDS", str(8 * 60 * 60))),
)
CORS(app)
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_MB * 1024 * 1024
register_transcription(app)

# ── Global state ─────────────────────────────────────────────────────────────
collection: chromadb.Collection | None = None
llm:        ChatOllama | ChatOpenAI | None = None
_guard_llm: ChatOllama | ChatOpenAI | None = None   # off-topic classifier
conversation_sessions: dict            = {}      # session_id → { memory, last_accessed }
_keyword_index:       dict | None      = None    # BM25 index over the collection's chunks
_keyword_index_stale: bool             = True    # rebuild on next use
_documents_lock = RLock()
_guest_cleanup_stop = Event()
_guest_cleanup_thread: Thread | None = None
atexit.register(_guest_cleanup_stop.set)


def _with_document_lock(func):
    """Keep document mutations and keyword-cache rebuilds consistent with cleanup."""
    @wraps(func)
    def wrapped(*args, **kwargs):
        with _documents_lock:
            return func(*args, **kwargs)
    return wrapped

def _get_guard_llm() -> ChatOllama | ChatOpenAI:
    """Return the off-topic classifier client, creating it on first use."""
    global _guard_llm
    if _guard_llm is None:
        _guard_llm = _create_guard_llm()
    return _guard_llm


@_with_document_lock
def _get_keyword_index() -> dict | None:
    """Return the BM25 keyword index, rebuilding it first if the documents changed."""
    global _keyword_index, _keyword_index_stale
    if collection is None:
        return None
    if _keyword_index_stale:
        _keyword_index = _build_keyword_index(collection)
        _keyword_index_stale = False
    return _keyword_index


def _mark_keyword_index_stale() -> None:
    """Call after documents are added or removed so the next search rebuilds the index."""
    global _keyword_index_stale
    _keyword_index_stale = True


# ── Helper: database connections ─────────────────────────────────────────────────
def get_connection():
    USERS_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(USERS_DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn

@contextmanager
def database_connection():
    conn = get_connection()

    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

# ── Helper: document registry ─────────────────────────────────────────────────
@_with_document_lock
def _load_doc_registry() -> dict:
    """Load the JSON registry of ingested documents."""
    if DOCUMENTS_JSON.exists():
        return json.loads(DOCUMENTS_JSON.read_text())
    return {}


@_with_document_lock
def _save_doc_registry(registry: dict) -> None:
    temporary = DOCUMENTS_JSON.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(registry, indent=2), encoding="utf-8")
    temporary.replace(DOCUMENTS_JSON)


def _get_guest_cleanup_collections() -> list:
    """Open document stores for deletion without needing embeddings or an LLM."""
    stores = [collection] if collection is not None else []
    if Path(CHROMA_DB_DIR).exists():
        client = chromadb.PersistentClient(path=CHROMA_DB_DIR)
        for item in client.list_collections():
            name = getattr(item, "name", item)
            # Older batch ingestion used LangChain's default collection name.
            if name in {"documents", "langchain"} and not (name == "documents" and collection is not None):
                stores.append(client.get_collection(name=name, embedding_function=None))
    return stores


@_with_document_lock
def _cleanup_expired_guest_documents(now: datetime | None = None) -> int:
    """Remove guest uploads aged 24 hours; keep incomplete removals for retry."""
    global _keyword_index
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    cutoff = now - timedelta(seconds=GUEST_DOCUMENT_TTL_SECONDS)
    registry = _load_doc_registry()
    expired = []
    root = KNOWLEDGE_BASE_DIR.resolve()
    for filename, info in registry.items():
        if not isinstance(info, dict):
            app.logger.warning("Skipping invalid document registry entry: %s", filename)
            continue
        guest_id = info.get("guest_id")
        if not isinstance(guest_id, str) or not guest_id:
            continue
        try:
            uploaded_at = datetime.fromisoformat(info["uploaded_at"])
            if uploaded_at.tzinfo is None:
                uploaded_at = uploaded_at.replace(tzinfo=timezone.utc)
        except (KeyError, TypeError, ValueError):
            app.logger.warning("Skipping guest document with invalid upload time: %s", filename)
            continue
        if uploaded_at > cutoff:
            continue
        filepath = KNOWLEDGE_BASE_DIR / filename
        if (Path(filename).name != filename or filepath.resolve().parent != root
                or filepath.resolve() == DOCUMENTS_JSON.resolve()):
            app.logger.warning("Skipping unsafe guest document path: %s", filename)
            continue
        expired.append((filename, filepath, guest_id))

    if not expired:
        return 0
    try:
        stores = _get_guest_cleanup_collections()
    except Exception:
        app.logger.exception("Could not open document stores for guest cleanup; will retry")
        return 0

    removed = 0
    for filename, filepath, guest_id in expired:
        invalidate_context = False
        try:
            sources = list(dict.fromkeys([
                str(filepath), filepath.as_posix(),
                str(filepath.resolve()), filepath.resolve().as_posix(),
            ]))
            for store in stores:
                data = store.get(where={"source": {"$in": sources}}, include=["metadatas"])
                ids = [chunk_id for chunk_id, metadata in zip(data["ids"], data["metadatas"])
                       if (metadata or {}).get("guest_id") in (guest_id, None)]
                if ids:
                    # A delete can partially succeed before raising, so evict caches on errors too.
                    invalidate_context = True
                    store.delete(ids=ids)
            filepath.unlink(missing_ok=True)
            del registry[filename]
            removed += 1
            invalidate_context = True
        except Exception:
            app.logger.exception("Could not finish deleting expired guest document %s; will retry", filename)
        finally:
            if invalidate_context:
                _keyword_index = None
                _mark_keyword_index_stale()
                conversation_sessions.clear()
    if removed:
        _save_doc_registry(registry)
    return removed


def _run_guest_cleanup_safely() -> None:
    try:
        _cleanup_expired_guest_documents()
    except Exception:
        app.logger.exception("Guest document cleanup failed; will retry")


def _guest_cleanup_loop() -> None:
    while not _guest_cleanup_stop.wait(GUEST_CLEANUP_INTERVAL_SECONDS):
        _run_guest_cleanup_safely()


@_with_document_lock
def _start_guest_cleanup() -> None:
    """Sweep at server startup, then once a minute even when there is no traffic."""
    global _guest_cleanup_thread
    if _guest_cleanup_thread is not None and _guest_cleanup_thread.is_alive():
        return
    _run_guest_cleanup_safely()
    _guest_cleanup_stop.clear()
    _guest_cleanup_thread = Thread(target=_guest_cleanup_loop, name="guest-document-cleanup", daemon=True)
    _guest_cleanup_thread.start()


# ── Helper: initialise / reload vector store ─────────────────────────────────
def _init_store() -> tuple[bool, str]:
    """Initialise (or reload) the ChromaDB collection and LLM. Returns (ok, message)."""
    global collection, llm

    try:
        collection = _create_collection()
        llm        = _create_llm()
        _mark_keyword_index_stale()
        return True, "Vector store loaded."
    except Exception as exc:
        return False, f"Failed to load vector store: {exc}"


def _evict_stale_sessions() -> None:
    """Remove sessions that have been idle longer than SESSION_TTL_SECONDS."""
    now     = time.monotonic()
    stale   = [sid for sid, s in list(conversation_sessions.items())
               if now - s.get("last_accessed", now) > SESSION_TTL_SECONDS]
    for sid in stale:
        conversation_sessions.pop(sid, None)


def _format_sources(chunks: list) -> list:
    """Turn the chunks an answer used into the source list the frontend shows."""
    sources = []
    for i, doc in enumerate(_dedup_chunks(chunks), 1):
        src     = doc.metadata.get("source", "Unknown")
        page    = doc.metadata.get("page", 0)
        snippet = doc.page_content[:150].replace("\n", " ")
        if len(doc.page_content) > 150:
            snippet += "..."
        sources.append({
            "id":         i,
            "file":       os.path.basename(src),
            "page":       page + 1,
            "snippet":    snippet,
            "full_snippet": doc.page_content.replace("\n", " "),
        })
    return sources


# ── Helper: creating users database tables ─────────────────────────────────────────────────
def _create_roles_table():
    with database_connection() as conn:
        cursor = conn.cursor()

        # Create roles table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS roles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT UNIQUE NOT NULL,
                can_upload_files BOOLEAN NOT NULL DEFAULT 0,
                files_get_saved BOOLEAN NOT NULL DEFAULT 0,
                can_start_server BOOLEAN NOT NULL DEFAULT 0,
                can_join_server BOOLEAN NOT NULL DEFAULT 0,
                can_select_model BOOLEAN NOT NULL DEFAULT 0,
                can_manage_users BOOLEAN NOT NULL DEFAULT 0
            )
        """)

        # Define roles and permissions
        roles = [
            # name, upload, save, start, join, model, manage
            ("Admin",  True, True, True, True, True, True),
            ("Worker", False, False, False, True, False, False),
            ("Guest",  True, False, False, False, True, False)
        ]

        # Insert or update existing roles
        cursor.executemany("""
            INSERT INTO roles (
                name,
                can_upload_files,
                files_get_saved,
                can_start_server,
                can_join_server,
                can_select_model,
                can_manage_users
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET
                can_upload_files = excluded.can_upload_files,
                files_get_saved = excluded.files_get_saved,
                can_start_server = excluded.can_start_server,
                can_join_server = excluded.can_join_server,
                can_select_model = excluded.can_select_model,
                can_manage_users = excluded.can_manage_users
        """, roles)

# ── Helper: fetch from database ─────────────────────────────────────────────────
def _create_users_table():
    with database_connection() as conn:
        # Serialize startup migrations when multiple server processes start together.
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY NOT NULL,
                username TEXT UNIQUE NOT NULL,
                full_name TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                role_id INTEGER NOT NULL,
                verification_status TEXT NOT NULL DEFAULT 'PENDING'
                    CHECK (verification_status IN ('VERIFIED', 'PENDING', 'REJECTED')),
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                theme_preference TEXT CHECK (theme_preference IN ('light', 'dark', 'red')),

                FOREIGN KEY (role_id)
                    REFERENCES roles(id)
                    ON DELETE RESTRICT
                    ON UPDATE CASCADE
            )
        """)
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(users)")}
        if "theme_preference" not in columns:
            conn.execute("""
                ALTER TABLE users ADD COLUMN theme_preference TEXT
                    CHECK (theme_preference IN ('light', 'dark', 'red'))
            """)


def _create_tab_sessions_table():
    with database_connection() as conn:
        # Guests have UUIDs but no account in users, so user_id is not a foreign key.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS tab_sessions (
                browser_session_id TEXT NOT NULL,
                tab_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                is_guest INTEGER NOT NULL DEFAULT 0 CHECK (is_guest IN (0, 1)),
                login_id TEXT NOT NULL UNIQUE,
                expires_at REAL NOT NULL,
                PRIMARY KEY (browser_session_id, tab_id)
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS tab_sessions_expiry ON tab_sessions(expires_at)")
        conn.execute("CREATE INDEX IF NOT EXISTS tab_sessions_user ON tab_sessions(user_id)")

def _create_app_settings_table():
    """ Table to keep track of whether guests are enabled or disabled.
    1 = enabled, 0 = disabled"""

    with database_connection() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS app_settings (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                guests_enabled INTEGER NOT NULL DEFAULT 1
                    CHECK (guests_enabled IN (0, 1))
            )
        """)
        conn.execute("INSERT OR IGNORE INTO app_settings (id, guests_enabled) VALUES (1, 1)")


def _request_tab_id():
    value = request.headers.get("X-Tab-ID", "")
    try:
        parsed = uuid.UUID(value)
    except (ValueError, AttributeError):
        return None
    return str(parsed) if str(parsed) == value.lower() else None


def _current_user():
    """Resolve this tab's login; cookie contents never grant an account role."""
    if "tab_user" in g:
        return g.tab_user
    g.tab_user = None
    browser_id = session.get("browser_session_id")
    tab_id = _request_tab_id()
    if not browser_id or not tab_id:
        return None
    with database_connection() as conn:
        row = conn.execute("""
            SELECT tab_sessions.user_id, tab_sessions.is_guest, tab_sessions.login_id,
                   users.id AS account_id, users.verification_status, roles.name AS role
            FROM tab_sessions
            LEFT JOIN users ON users.id = tab_sessions.user_id
            LEFT JOIN roles ON roles.id = users.role_id
            WHERE browser_session_id = ? AND tab_id = ? AND expires_at > ?
        """, (browser_id, tab_id, time.time())).fetchone()
    if row is not None and (row["is_guest"] or row["account_id"] is not None):
        g.tab_user = {
            "user_id": row["user_id"],
            "role": "Guest" if row["is_guest"] else row["role"],
            "verification_status": "VERIFIED" if row["is_guest"] else row["verification_status"],
            "login_id": row["login_id"],
        }
    return g.tab_user


def _current_user_role():
    user = _current_user()
    return user["role"] if user else None


def _current_user_id():
    user = _current_user()
    return user["user_id"] if user else None


def _discard_login_memory(login_id):
    prefix = f"tab:{login_id}:"
    for key in list(conversation_sessions):
        if key.startswith(prefix):
            conversation_sessions.pop(key, None)


def logout_all_guests(conn: sqlite3.Connection | None = None) -> int:
    """Revoke every guest login and its memory, preserving account logins and cookies.

    Pass a connection to include revocation in the caller's transaction.
    """
    if conn is None:
        with database_connection() as connection:
            return logout_all_guests(connection)

    logins = conn.execute("SELECT login_id FROM tab_sessions WHERE is_guest = 1").fetchall()
    conn.execute("DELETE FROM tab_sessions WHERE is_guest = 1")
    for login in logins:
        _discard_login_memory(login["login_id"])
    return len(logins)


def _start_tab_login(user_id, *, is_guest=False) -> bool:
    browser_id = session["browser_session_id"]
    tab_id = _request_tab_id()
    now = time.time()
    with database_connection() as conn:
        if is_guest:
            # Serialize this final policy check with disabling/revoking guests.
            # A registration that started before the toggle must not add a login afterward.
            conn.execute("BEGIN IMMEDIATE")
            setting = conn.execute("SELECT guests_enabled FROM app_settings WHERE id = 1").fetchone()
            if setting is None or setting["guests_enabled"] != 1:
                return False
        old = conn.execute(
            "SELECT login_id FROM tab_sessions WHERE browser_session_id = ? AND tab_id = ?",
            (browser_id, tab_id),
        ).fetchone()
        conn.execute("DELETE FROM tab_sessions WHERE expires_at <= ?", (now,))
        conn.execute("""
            INSERT INTO tab_sessions (browser_session_id, tab_id, user_id, is_guest, login_id, expires_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(browser_session_id, tab_id) DO UPDATE SET
                user_id = excluded.user_id,
                is_guest = excluded.is_guest,
                login_id = excluded.login_id,
                expires_at = excluded.expires_at
        """, (browser_id, tab_id, user_id, int(is_guest), str(uuid.uuid4()),
              now + app.config["AUTH_SESSION_TTL_SECONDS"]))
    if old:
        _discard_login_memory(old["login_id"])
    g.pop("tab_user", None)
    return True


def _conversation_key(session_id):
    return f"tab:{_current_user()['login_id']}:{session_id}"


@app.before_request
def require_tab_authentication():
    if request.method == "OPTIONS":
        return None
    if request.endpoint in {"register_user", "login_user", "logout_user"}:
        if not _request_tab_id():
            return jsonify({"error": "A valid X-Tab-ID header is required."}), 400
        if request.endpoint != "logout_user" and not session.get("browser_session_id"):
            return jsonify({"error": "Initialize the browser session before logging in."}), 401
    if request.endpoint in {"chat", "list_documents", "upload_document", "delete_document", "clear_conversation"}:
        if not _current_user():
            return jsonify({"error": "Please log in."}), 401


@app.after_request
def prevent_auth_response_caching(response):
    if (request.path.startswith("/users") or request.path.startswith("/roles/")
            or request.path.startswith("/api/documents") or request.path in {"/chat", "/api/clear"}):
        response.headers["Cache-Control"] = "no-store"
    return response



def _initialize_sqlite():
    """Create account tables before requests. Repeating this keeps existing rows."""
    _create_roles_table()
    _create_users_table()
    _create_tab_sessions_table()
    _create_app_settings_table()


# ═══════════════════════════════════════════════════════════════════════════════
#  Routes
# ═══════════════════════════════════════════════════════════════════════════════

def _rewrite_feedback_answer(snapshot, feedback):
    from feedback_rewrite import rewrite_answer

    if collection is None:
        ok, _ = _init_store()
        if not ok:
            raise RuntimeError("The assistant is not ready for rewriting.")
    answer, chunks = rewrite_answer(snapshot, feedback, collection, llm, _get_keyword_index)
    return {"reply": answer, "metadata": {"sources": _format_sources(chunks)}}


app.extensions["feedback_rewriter"] = _rewrite_feedback_answer


@app.route("/chat", methods=["POST"])
def chat():
    """
    Main chat endpoint — matches the contract the Next.js proxy expects.
    Body:   { message: str, history: list, session_id?: str }
    Reply:  { reply: str, session_id: str, metadata: { sources: [] } }
    """
    if _current_user_role() == "Guest" and not guest_is_enabled():
        logout_user()
        return jsonify({"error": "Admin has disabled guest features"}), 403
    try:
        data       = request.get_json(silent=True) or {}
        message    = (data.get("message") or "").strip()
        session_id = data.get("session_id") or "default"
        conversation_key = _conversation_key(session_id)
        guest_id = _current_user_id() if _current_user_role() == "Guest" else ""

        if not message:
            return jsonify({"error": "Message cannot be empty"}), 400

        # Evict idle sessions to prevent unbounded memory growth
        _evict_stale_sessions()

        # Lazy-init ChromaDB collection
        if collection is None:
            ok, msg = _init_store()
            if not ok:
                return jsonify({
                    "reply":      "The assistant isn't ready yet. Please upload a document first.",
                    "session_id": session_id,
                    "metadata":   {"sources": []},
                }), 503

        # Guard: no documents uploaded yet
        if collection.count() == 0:
            return jsonify({
                "reply":      "No documents have been uploaded yet. Please upload a document using the sidebar before asking questions.",
                "session_id": session_id,
                "metadata":   {"sources": []},
            })

        # When a document-choice button resolves a prior question, preserve the
        # original question with the answer snapshot used by feedback storage.
        # Capture it before answer_question, which clears pending_clarification.
        session_data = conversation_sessions.get(conversation_key, {})
        g.feedback_question = (session_data.get("pending_clarification") or {}).get("original_question", message)

        result = answer_question(
            message,
            conversation_sessions,
            conversation_key,
            collection,
            llm,
            _get_guard_llm,
            lambda: sum(
                (info.get("guest_id") or "") == guest_id
                for info in _load_doc_registry().values()
            ),
            _get_keyword_index,
            guest_id=guest_id,
        )

        metadata = {"sources": _format_sources(result["chunks"])}
        if result["clarification"]:
            metadata["clarification"] = result["clarification"]
        return jsonify({
            "reply":      result["reply"],
            "session_id": session_id,
            "metadata":   metadata,
        })

    except ConnectionError as exc:
        traceback.print_exc()
        return jsonify({
            "reply":      ("The local AI model isn't reachable right now. Please make sure Ollama is running and try again."
                           if _llm_settings()[0] == "ollama" else
                           "OpenAI isn't reachable right now. Please check your connection and try again."),
            "session_id": session_id,
            "metadata":   {"sources": []},
        }), 503
    except Exception as exc:
        traceback.print_exc()
        return jsonify({"error": str(exc)}), 500


@app.route("/api/documents", methods=["GET"])
@_with_document_lock
def list_documents():
    """Return a list of all uploaded/ingested documents."""
    registry = _load_doc_registry()
    """docs = [
        {"filename": name, "chunks": info.get("chunks", 0), "uploaded_at": info.get("uploaded_at", "")}
        for name, info in registry.items()
    ]"""
    docs = []
    if _current_user_role() == "Guest":
        for name, info in registry.items():
            if info.get("guest_id", None) == _current_user_id():
                docs.append({"filename": name, "chunks": info.get("chunks", 0), "uploaded_at": info.get("uploaded_at", "")})
    else:
        for name, info in registry.items():
            if info.get("guest_id", None) is None:
                docs.append({"filename": name, "chunks": info.get("chunks", 0), "uploaded_at": info.get("uploaded_at", "")})

    return jsonify({"documents": docs})


@app.route("/api/documents/upload", methods=["POST"])
@_with_document_lock
def upload_document():
    """Upload and ingest a PDF file."""
    if _current_user_role() == "Guest" and not guest_is_enabled():
        logout_user()
        return jsonify({"error": "Admin has disabled guest features"}), 403

    if "file" not in request.files:
        return jsonify({"success": False, "message": "No file field in request"}), 400

    file = request.files["file"]
    ext = Path(file.filename).suffix.lower() if file.filename else ""
    if not file.filename or ext not in ALLOWED_EXTENSIONS:
        allowed = ", ".join(sorted(ALLOWED_EXTENSIONS))
        return jsonify({"success": False, "message": f"Unsupported file type. Allowed: {allowed}"}), 400

    # increment the filename if one already exists
    registry = _load_doc_registry()
    original = Path(secure_filename(Path(file.filename).name))
    filename = original.name
    count = 1

    while filename in registry or (KNOWLEDGE_BASE_DIR / filename).exists():
        filename = f"{original.stem}_{count}{original.suffix}"
        count += 1

    filepath = KNOWLEDGE_BASE_DIR / filename
    file.save(filepath)

    # Ensure ChromaDB collection is initialised before ingestion
    if collection is None:
        ok, msg = _init_store()
        if not ok:
            filepath.unlink(missing_ok=True)
            return jsonify({"success": False, "message": msg}), 503

    # Use the authenticated identity for both chunk metadata and the registry.
    guest_id = _current_user_id() if _current_user_role() == "Guest" else None
    ok, msg, chunk_count = _ingest_file(filepath, collection, guest_id=guest_id)
    if not ok:
        filepath.unlink(missing_ok=True)
        return jsonify({"success": False, "message": msg}), 500
    _mark_keyword_index_stale()

    # Update registry
    registry = _load_doc_registry()
    registry[filename] = {"chunks": chunk_count, "guest_id": guest_id, "uploaded_at": datetime.now(timezone.utc).isoformat()}
    _save_doc_registry(registry)

    # Clear sessions so they don't use stale context
    conversation_sessions.clear()

    return jsonify({"success": True, "message": msg, "filename": filename, "chunks": chunk_count})


@app.route("/api/documents/<filename>", methods=["DELETE"])
@_with_document_lock
def delete_document(filename: str):
    """
    Delete a document file and remove its vectors from ChromaDB.
    ChromaDB supports selective deletion by metadata — no full index rebuild needed.
    """
    if _current_user_role() == "Guest" and not guest_is_enabled():
        logout_user()
        return jsonify({"error": "Admin has disabled guest features"}), 403

    registry = _load_doc_registry()
    if filename not in registry:
        return jsonify({"success": False, "message": "Document not found"}), 404

    owner = _current_user_id() if _current_user_role() == "Guest" else ""
    if (registry[filename].get("guest_id") or "") != owner:
        return jsonify({"success": False, "message": "You cannot delete another owner's document."}), 403

    # Remove the file from disk
    (KNOWLEDGE_BASE_DIR / filename).unlink(missing_ok=True)

    # Remove from registry
    del registry[filename]
    _save_doc_registry(registry)

    # Selectively delete only this document's vectors — no rebuild required
    collection.delete(where={"source": str(KNOWLEDGE_BASE_DIR / filename)})
    _mark_keyword_index_stale()

    # Clear sessions so memory doesn't reference deleted content
    conversation_sessions.clear()

    return jsonify({"success": True, "message": f"{filename} deleted successfully."})


@app.route("/api/clear", methods=["POST"])
def clear_conversation():
    """Clear conversation history for a session."""
    data       = request.get_json(silent=True) or {}
    session_id = data.get("session_id", "default")
    conversation_sessions.pop(_conversation_key(session_id), None)
    return jsonify({"status": "success", "message": "Conversation cleared."})


@app.route("/users/session", methods=["POST"])
def initialize_browser_session():
    """Create a stable browser credential; each tab authenticates separately."""
    with database_connection() as conn:
        conn.execute("DELETE FROM tab_sessions WHERE expires_at <= ?", (time.time(),))
    if not session.get("browser_session_id"):
        # Old account cookies are deliberately not migrated into a tab login.
        session.clear()
        session["browser_session_id"] = secrets.token_urlsafe(32)
    return "", 204


@app.route("/users/register", methods=["POST"])
def register_user():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Expected a JSON object."}), 400
    username = data.get("username")
    password = data.get("password")
    full_name = data.get("full_name")
    role = data.get("role")
    if role not in ["Worker", "Admin", "Guest"]:
        return jsonify({"error": "Valid role not in entry"}), 400
    if role == "Guest":
        if not guest_is_enabled():
            return jsonify({"error": "Admin has disabled guest features."}), 403
        user_id = str(uuid.uuid4())
        if not _start_tab_login(user_id, is_guest=True):
            return jsonify({"error": "Admin has disabled guest features."}), 403
        return jsonify({"user_id": user_id, "verification_status": "VERIFIED"})
    if not isinstance(username, str) or not username.strip():
        return jsonify({"error": "Username must be a non-empty string."}), 400
    if not isinstance(password, str) or not password:
        return jsonify({"error": "Password must be a non-empty string."}), 400
    if not isinstance(full_name, str) or not full_name:
            return jsonify({"error": "Full name must be a non-empty string."}), 400
    username = username.strip()

    try:
        user_id = str(uuid.uuid4())
        hashed = password_hasher.hash(password)

        with database_connection() as conn:
            # Check if username already exists in database
            username_already_exists = conn.execute(
                "SELECT username FROM users WHERE username = ?",
                (username,)
            ).fetchone()
            if username_already_exists:
                return jsonify({"error": "Username already exists"}), 409
            
            # Get the role id of the given role
            role_row = conn.execute(
                "SELECT id FROM roles WHERE name = ?",
                (role,)
            ).fetchone()
            if role_row is None:
                app.logger.error("Registration failed: Worker role is missing.")
                return jsonify({"error": "Registration is temporarily unavailable."}), 503
            role_id = role_row["id"]

            # If this is the first admin, they are automatically verified
            verification_status = "PENDING"
            if role == "Admin":
                existing_admin = conn.execute(
                    "SELECT username FROM users WHERE role_id = ? AND verification_status = ?",
                    (role_id, "VERIFIED")
                ).fetchone()
                if existing_admin is None:
                    verification_status = "VERIFIED"
            
            conn.execute("""
                INSERT INTO users (
                    id,
                    username,
                    full_name,
                    password_hash,
                    role_id,
                    verification_status
                )
                VALUES (?, ?, ?, ?, ?, ?)
            """, (
                user_id,
                username,
                full_name,
                hashed,
                role_id,
                verification_status
            ))

        _start_tab_login(user_id)
        return jsonify({"user_id": user_id, "verification_status": verification_status}), 201
    except sqlite3.IntegrityError as exc:
        if "users.username" in str(exc):
            return jsonify({"error": "Username already exists."}), 409
        app.logger.exception("Registration failed due to a database constraint.")
        return jsonify({"error": "Unable to register user."}), 500
    except Exception:
        app.logger.exception("Registration failed.")
        return jsonify({"error": "Unable to register user."}), 500

@app.route("/users/login", methods=["POST"])
def login_user():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Expected a JSON object."}), 400
    given_username = data.get("username")
    given_password = data.get("password")
    if not isinstance(given_username, str) or not given_username.strip():
        return jsonify({"error": "Username must be a non-empty string."}), 400
    if not isinstance(given_password, str) or not given_password:
        return jsonify({"error": "Password must be a non-empty string."}), 400

    try:
        with database_connection() as conn:
            user = conn.execute(
                "SELECT id, password_hash, verification_status, role_id FROM users WHERE username = ?",
                (given_username.strip(),)
            ).fetchone()

        if user is None or not password_hasher.verify(given_password, user["password_hash"]):
            return jsonify({"error": "Invalid username or password."}), 401

        _start_tab_login(user["id"])
        return jsonify({"user_id": user["id"], "verification_status": user["verification_status"]}), 200
    except Exception:
        app.logger.exception("Login failed.")
        return jsonify({"error": "Unable to log in."}), 500


@app.route("/users/logout", methods=["POST"])
def logout_user():
    """Revoke only this tab's login, leaving the shared browser cookie intact."""
    if not session.get("browser_session_id"):
        return "", 204
    with database_connection() as conn:
        row = conn.execute(
            "SELECT login_id FROM tab_sessions WHERE browser_session_id = ? AND tab_id = ?",
            (session["browser_session_id"], _request_tab_id()),
        ).fetchone()
        conn.execute(
            "DELETE FROM tab_sessions WHERE browser_session_id = ? AND tab_id = ?",
            (session["browser_session_id"], _request_tab_id()),
        )
    if row:
        _discard_login_memory(row["login_id"])
    g.pop("tab_user", None)
    return "", 204


def _feedback_owner():
    user = _current_user()
    if user is None:
        return None
    if user["role"] == "Guest":
        return f"guest:{user['login_id']}"
    return f"account:{user['user_id']}"


# Feedback is stored separately from the document collection.  It does not
# alter retrieval, prompts, citations, or the RAG answer flow.
register_feedback(app, CHROMA_DB_DIR, _llm_settings()[1], _feedback_owner)


@app.route("/roles/permissions", methods=["POST"])
def get_role_permissions():
    role = _current_user_role()
    if not role:
        return jsonify({"error": "Please log in to view your permissions."}), 401

    with database_connection() as conn:
        role_info = conn.execute(
            "SELECT * FROM roles WHERE name = ?",
            (role,)
        ).fetchone()
    
    if role_info:
        return jsonify({
            "name": role_info["name"],
            "can_upload_files": role_info["can_upload_files"],
            "files_get_saved": role_info["files_get_saved"],
            "can_start_server": role_info["can_start_server"],
            "can_join_server": role_info["can_join_server"],
            "can_select_model": role_info["can_select_model"],
            "can_manage_users": role_info["can_manage_users"]
        }), 200
    else:
        return jsonify({"error": "Failed to fetch role info."}), 500

@app.route("/users", methods=["GET"])
def get_all_users():
    if _current_user_role() != "Admin":
        return jsonify({"error": "Admin access required."}), 403
    
    with database_connection() as conn:
        users = conn.execute(
            "SELECT users.id, users.username, users.full_name, users.verification_status, roles.name FROM users JOIN roles ON users.role_id = roles.id WHERE verification_status = ?",
            ("VERIFIED",)
        ).fetchall()

        pending = conn.execute(
            "SELECT users.id, users.username, users.full_name, users.verification_status, roles.name FROM users JOIN roles ON users.role_id = roles.id WHERE verification_status = ?",
            ("PENDING",)
        ).fetchall()

    return jsonify({"verified_users": [dict(user) for user in users], "pending_users": [dict(pender) for pender in pending]}), 200

@app.route("/users/verify", methods=["POST"])
def verify_single_user():
    if _current_user_role() != "Admin":
        return jsonify({"error": "Admin access required."}), 403
    
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Expected a JSON object."}), 400
    user_id = data.get("user_id")
    if not user_id or not isinstance(user_id, str):
        return jsonify({"error": "No valid user ID recieved"}), 400
    new_status = data.get("verification_status")
    if not new_status or new_status not in ["VERIFIED", "REJECTED"]:
        return jsonify({"error": "Recieved invalid verification"}), 400

    with database_connection() as conn:
        conn.execute(
            "UPDATE users SET verification_status = ? WHERE id = ?",
            (new_status, user_id,)
        )
    return jsonify({"message": "User verified!"}), 200

@app.route("/users/delete", methods=["DELETE"])
def delete_user():
    if _current_user_role() != "Admin":
        return jsonify({"error": "Admin access required."}), 403

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Expected a JSON object."}), 400
    user_id = data.get("user_id")
    if not isinstance(user_id, str) or not user_id.strip():
        return jsonify({"error": "No valid user ID received."}), 400

    with database_connection() as conn:
        deleted = conn.execute(
            "DELETE FROM users WHERE id = ?",
            (user_id,)
        )
        if deleted.rowcount == 0:
            return jsonify({"error": "User not found"}), 404

        logins = conn.execute("SELECT login_id FROM tab_sessions WHERE user_id = ?", (user_id,)).fetchall()
        conn.execute("DELETE FROM tab_sessions WHERE user_id = ?", (user_id,))
    for login in logins:
        _discard_login_memory(login["login_id"])
    g.pop("tab_user", None)
    return jsonify({"message": "User successfully deleted!"}), 200

@app.route("/users/change-role", methods=["POST"])
def change_role():
    if _current_user_role() != "Admin":
        return jsonify({"error": "Admin access required."}), 403
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Expected a JSON object."}), 400
    user_id = data.get("user_id")
    if not isinstance(user_id, str) or not user_id.strip():
        return jsonify({"error": "No valid user ID received."}), 400
    new_role = data.get("role")
    if new_role not in ["Admin", "Worker"]:
        return jsonify({"error": "No valid role received."}), 400

    with database_connection() as conn:
        role_row = conn.execute(
            "SELECT id FROM roles WHERE name = ?",
            (new_role,)
        ).fetchone()

        if role_row is None:
            return jsonify({"error": "Role not found"}), 404

        updated = conn.execute(
            "UPDATE users SET role_id = ? WHERE id = ?",
            (role_row["id"], user_id,)
        )
        if updated.rowcount == 0:
            return jsonify({"error": "User not found"}), 404
    g.pop("tab_user", None)
    return jsonify({"message": "Role successfully changed!"}), 200

@app.route("/users/verification-status", methods=["GET"])
def get_verification_status():
    user = _current_user()
    if not user:
        return jsonify({"error": "Please log in."}), 401
    return jsonify({"verification_status": user["verification_status"]})


@app.route("/users/theme", methods=["GET", "PUT"])
def user_theme_preference():
    """Read or save the current account's theme, including unverified accounts."""
    user = _current_user()
    if not user:
        return jsonify({"error": "Please log in."}), 401

    if request.method in {"GET", "HEAD"}:
        if user["role"] == "Guest":
            return jsonify({"theme": None, "user_id": None, "login_id": user["login_id"]})
        with database_connection() as conn:
            row = conn.execute(
                "SELECT theme_preference FROM users WHERE id = ?", (user["user_id"],)
            ).fetchone()
        if row is None:
            return jsonify({"error": "Please log in."}), 401
        return jsonify({
            "theme": row["theme_preference"],
            "user_id": user["user_id"],
            "login_id": user["login_id"],
        })

    if user["role"] == "Guest":
        return jsonify({"error": "Guest themes are only saved in this browser."}), 403
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Expected a JSON object."}), 400
    theme = data.get("theme")
    if not isinstance(theme, str) or theme not in ("light", "dark", "red"):
        return jsonify({"error": "Theme must be light, dark, or red."}), 400
    if not isinstance(data.get("user_id"), str) or not isinstance(data.get("login_id"), str):
        return jsonify({"error": "The account and sign-in identifiers are required."}), 400
    if data["user_id"] != user["user_id"] or data["login_id"] != user["login_id"]:
        return jsonify({"error": "Your sign-in changed. Reload before saving your theme."}), 409

    with database_connection() as conn:
        # Recheck the login in the UPDATE itself so logout/account switches cannot
        # turn a delayed settings save into a write for a different login.
        updated = conn.execute("""
            UPDATE users SET theme_preference = ?
            WHERE id = ? AND EXISTS (
                SELECT 1 FROM tab_sessions
                WHERE browser_session_id = ? AND tab_id = ? AND user_id = users.id
                    AND login_id = ? AND is_guest = 0 AND expires_at > ?
            )
        """, (theme, user["user_id"], session["browser_session_id"], _request_tab_id(),
              user["login_id"], time.time()))
        if updated.rowcount != 1:
            return jsonify({"error": "Your sign-in changed. Reload before saving your theme."}), 409
    return jsonify({"theme": theme, "user_id": user["user_id"], "login_id": user["login_id"]})


def guest_is_enabled() -> bool:
    """Return the saved policy for internal checks; missing settings deny guest access."""
    with database_connection() as conn:
        row = conn.execute(
            "SELECT guests_enabled FROM app_settings WHERE id = 1"
        ).fetchone()
    return row is not None and row["guests_enabled"] == 1


@app.route("/guest/status", methods=["GET"])
def get_guest_enabled():
    return jsonify({"guests_enabled": guest_is_enabled()}), 200


@app.route("/guest/enable", methods=["POST"])
def enable_guest():
    """Receive 'enabled' or 'disabled' and persist the policy for a verified admin."""
    user = _current_user()
    if not user or user["role"] != "Admin" or user["verification_status"] != "VERIFIED":
        return jsonify({"error": "Admin access required."}), 403
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Expected a JSON object."}), 400
    enabled = data.get("enabled")
    if not isinstance(enabled, str) or enabled not in ("enabled", "disabled"):
        return jsonify({"error": "No valid enable/disable status received."}), 400
    enabled = int(enabled == "enabled")

    with database_connection() as conn:
        conn.execute(
            """INSERT INTO app_settings (id, guests_enabled) VALUES (1, ?)
               ON CONFLICT(id) DO UPDATE SET guests_enabled = excluded.guests_enabled""",
            (enabled,),
        )
        if not enabled:
            logout_all_guests(conn)
    return jsonify({"guests_enabled": bool(enabled)}), 200



@app.route("/api/health", methods=["GET"])
def health():
    """Health / readiness check."""
    has_api_key  = bool(os.getenv("OPENAI_API_KEY"))
    has_docs     = collection is not None and collection.count() > 0
    llm_error    = (_ollama_status() if _llm_settings()[0] == "ollama" else
                    None if has_api_key else "OPENAI_API_KEY not set in environment.")
    return jsonify({
        "status":          "healthy",
        "has_documents":   has_docs,
        "llm_error":       llm_error,
        "ready":           has_docs and collection is not None and llm_error is None,
        "active_sessions": len(conversation_sessions),
    })


# ── Startup ──────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    print("\n" + "=" * 60)
    print("  Kuldeep RAG Chatbot  —  Flask Backend (ChromaDB)")
    print("=" * 60)
    _initialize_sqlite()
    _init_store()   # best-effort on startup; 
    # Debug mode serves requests in the reloader child, not its parent process.
    if os.environ.get("WERKZEUG_RUN_MAIN") == "true":
        _start_guest_cleanup()
    print("  Open: http://localhost:5000")
    print("=" * 60 + "\n")
    app.run(debug=True, host="0.0.0.0", port=5000)

