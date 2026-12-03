# Kuldeep RAG Chatbot

A Retrieval-Augmented Generation (RAG) chatbot with document upload, multi-document querying, and voice transcription.

**Stack:** Flask + LangChain + ChromaDB + Ollama (backend) · Next.js 15 + React 19 + TypeScript + Tailwind CSS (frontend)

---

## Continuous integration

`.github/workflows/ci.yml` runs on pull requests targeting `main`, pushes to
`main`, and manual workflow runs. It provides two checks:

- **Backend tests**: Python 3.12 runs the mocked Flask unit tests using
  `backend/requirements-test.txt`. Test dependency versions are kept aligned
  with `backend/requirements-runtime.txt`. Ollama chat and embedding clients are mocked;
  no API key, running backend, Ollama server, downloaded models, or vector
  database is required. These tests do not validate the full RAG dependency
  installation or live model quality; the evaluation scripts remain separate.
- **Frontend build**: Node.js 22 installs the lockfile with `npm ci`, checks
  TypeScript, and builds the Next.js application. The build needs network access
  to download the Google fonts used by the layout.

To run the same checks locally, from `backend/` in a Python virtual environment:

```shell
python -m pip install -r requirements-test.txt
python -m pytest tests -v
```

Backend tests create a separate temporary directory for each run under
`backend/.pytest-tmp/` and remove it when the run finishes. This avoids Windows
permission errors caused by another account owning `%TEMP%/pytest-of-<username>`.
The same setup works when running `python -m pytest backend/tests -v` from the
project root. An explicit `--basetemp` option overrides this default.

From `frontend/`:

```shell
npm ci
npm test
npx tsc --noEmit
npm run build
```

## Prerequisites

The following must be installed **manually** before running any startup script. `start-dev.ps1 -InstallDeps` will not install these for you.

### Python 3.10+
Download from [python.org](https://www.python.org/downloads/) or via winget:
```powershell
winget install Python.Python.3.13
```
Make sure `python` is on your `PATH` (tick "Add to PATH" during install on Windows).

### Python virtual environment
Create the venv once at the project root before first use:
```powershell
python -m venv venv
```
The start script looks for `venv\Scripts\python.exe` (root) or `backend\venv\Scripts\python.exe` and will throw an error if neither exists.

### Node.js 18+
Download from [nodejs.org](https://nodejs.org/) or via winget:
```powershell
winget install OpenJS.NodeJS.LTS
```
`npm` must be on your `PATH`. The start script calls `npm run dev` (and `npm install` with `-InstallDeps`) and will fail silently if Node isn't found.

### Ollama
Install Ollama and download the chat and embedding models used by the app:
```powershell
ollama pull qwen2.5:7b
ollama pull nomic-embed-text:v1.5
```
The app uses Ollama for answers, feedback rewrites, and document embeddings.

---

### What `-InstallDeps` handles automatically
Once the above are in place, passing `-InstallDeps` to the start script will:
- Run `pip install -r backend/requirements.txt` (Python packages: Flask, LangChain, ChromaDB, etc.)
- Run `npm install` in `frontend/` (Next.js and all JS dependencies)

You only need to do this once after cloning, or when dependencies change.

---

## Environment Setup

See [tab-specific authentication](docs/AUTHENTICATION.md) for independent tab
logins, session expiration, and cookie configuration.

For microphone transcription, the backend runs the English-only Whisper `base.en`
model locally with faster-whisper. The one-time setup downloads
`Systran/faster-whisper-base.en` from Hugging Face. Follow the instructions for
your installation in the [local speech setup guide](docs/LOCAL_SPEECH.md).

Create a `.env` file in the project root (one already exists as a template):

```env
OLLAMA_MODEL=qwen2.5:7b
OLLAMA_BASE_URL=http://localhost:11434

# Optional overrides
CHUNK_SIZE=1000
CHUNK_OVERLAP=200
```

`FLASK_URL` tells the Next.js server how to reach Flask. With Docker Compose,
set `FLASK_URL=http://backend:5000` in the root `.env`; Docker resolves the service
name automatically, including when Caddy hosts the public domain. For manual
local startup, copy `frontend/.env.local.example` to `frontend/.env.local` and
use `FLASK_URL=http://localhost:5000`. `start-dev.ps1` already supplies that local
default. Next.js does not read the root `.env` directly during manual startup.
See [choosing FLASK_URL](docs/DEPLOYMENT.md#choosing-flask_url) for separate backend
hosts, connectivity checks, and when a frontend rebuild is required.

---

## Startup

### Give users prebuilt Docker images

From the repository root, run the following on a machine with Python 3.8+ and
Docker 28+ with Buildx and Linux containers.

```shell
python scripts/package_release.py
```

Send `dist/shopfloor-assistant.zip` to a user with the same CPU architecture.
They install Docker and Ollama, extract the ZIP and follow `START-HERE.txt` to
run locally or serve their own HTTPS domain with Caddy. The **Package Docker
release** GitHub Actions workflow also builds and tests a Linux amd64 ZIP.
See [distributing the application](docs/DISTRIBUTION.md) for architecture
selection, model downloads, administrator setup and updates.

### Host on your own domain with Caddy

See [the server deployment guide](docs/DEPLOYMENT.md) for DNS, HTTPS, Ollama,
and persistent data setup. The optional `compose.caddy.yaml` adds Caddy with
automatic certificates and configures the app for its public HTTPS origin.
After setting `APP_DOMAIN` and `FLASK_SECRET_KEY` in the root `.env` and preparing
the data/model folders, start it with:

```shell
docker compose -f compose.yaml -f compose.caddy.yaml up -d --build
```

The existing `docker compose up` workflow below still serves local development
on `http://localhost:3000`.

### Run with Docker Compose

Docker Compose builds the frontend and backend images. Each machine running
the app also needs Ollama and the local data and model directories.

1. Start **Docker Desktop** and **Ollama**.
2. On a new computer, download the Ollama models:

   ```powershell
   ollama pull qwen2.5:7b
   ollama pull nomic-embed-text:v1.5
   ```

3. From the project folder, create a root `.env` from `backend/.env.example`
   if you don't already have one. Set a stable `FLASK_SECRET_KEY` for the
   installation. For Ollama running on the Docker Desktop host, leave
   `OLLAMA_BASE_URL` unset or use `http://host.docker.internal:11434`.

4. Provide the local folders `chroma_db`, `knowledge_base`,
   `backend/users_database`, and `.models`. For an existing installation,
   use its data folders to retain documents and accounts. For a fresh
   installation, create the first three folders and follow the speech setup
   above to download the local Whisper model into `.models`. Upload documents
   through the app before using document chat.

5. Build the images and start the app:

```powershell
docker compose up --build
```

`docker compose up --build` builds the frontend and backend images and starts
the app in one step. Run it the first time and after changing app code or a Dockerfile.
Use `docker compose up` to start the app with the images you already built.
Use `docker compose build` to build the images without starting the app.

Keep that terminal window open, then open **http://localhost:3000**. Docker
starts both the frontend and backend. Ollama stays running on Windows; Docker
connects to it automatically.

To stop the app, press **Ctrl+C** in that terminal. Your documents and database
stay in the project folder.

### Quick start (both servers)

```powershell
.\start-dev.ps1
```

This opens two terminal windows — one for the backend (port 5000) and one for the frontend (port 3000).

Once both are ready, open: **http://localhost:3000**

---

### First-time setup (install dependencies)

```powershell
.\start-dev.ps1 -InstallDeps
```

This runs `pip install -r requirements.txt` and `npm install` before starting.

---

### Start only one server

```powershell
.\start-dev.ps1 -NoFrontend   # backend only (port 5000)
.\start-dev.ps1 -NoBackend    # frontend only (port 3000)
```

---

## Stopping

```powershell
.\stop-dev.ps1
```

Kills all processes spawned by `start-dev.ps1` and frees ports 5000 and 3000.

---

## Manual Startup (without the scripts)

### To Start virtual envrionment
```powershell
.\venv\Scripts\Activate.ps1
```

### Backend

```powershell
# From the project root, with your venv activated:
cd backend
python run.py
```

### Frontend

```powershell
cd frontend
npm run dev
```

---

## Pre-loading Documents (optional)

To bulk-ingest PDFs into the vector database before starting the server (instead of file upload buttons in the app):

```powershell
cd backend
python ingest.py                        # ingest all files in knowledge_ba

se/
python ingest.py path/to/document.pdf   # ingest a single file
```

Supported upload formats (via the UI or ingest script): `.pdf`, `.txt`, `.md`, `.json`, `.docx`, `.csv`, `.tsv`, `.html`

Guest uploads expire 24 hours after their recorded upload time. The backend checks
at startup and every minute while running, deleting expired guest files, their
Chroma chunks, and document-registry entries, then clearing cached document context.
Shared documents are retained. If the backend is stopped, cleanup catches up on
the next start. Failed deletions are retried on the next sweep. Guest entries with
missing or invalid upload timestamps are skipped and logged for repair.

---

## API Endpoints (Backend — port 5000)

| Method | Path | Description |
|--------|------|-------------|
| `POST` | `/chat` | Send a message (used by Next.js proxy) |
| `GET` | `/api/documents` | List uploaded documents |
| `POST` | `/api/documents/upload` | Upload and ingest a document |
| `DELETE` | `/api/documents/<filename>` | Delete a document and its vectors |
| `POST` | `/api/clear` | Clear conversation history for a session |
| `GET` | `/api/health` | Health check |

---

## Project Structure

```
kuldeep-chatbot/
├── .env                    # API keys and config
├── start-dev.ps1           # Start both servers
├── stop-dev.ps1            # Stop both servers
├── backend/
│   ├── app.py              # Flask app + RAG pipeline
│   ├── ingest.py           # Batch document ingestion script
│   ├── run.py              # Backend entry point
│   ├── requirements.txt    # Python dependencies
│   ├── knowledge_base/     # Uploaded documents
│   └── chroma_db/          # Vector database (auto-generated)
└── frontend/
    ├── src/
    │   ├── app/            # Next.js pages and API routes
    │   └── components/     # React UI components
    └── package.json
```
