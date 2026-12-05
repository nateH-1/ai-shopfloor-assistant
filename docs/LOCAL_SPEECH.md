# Local speech-to-text

The default speech-to-text model is the English-only Whisper `base.en`.
Next.js forwards the browser's microphone recording to Flask at
`POST /api/transcribe`. The backend transcribes it locally with faster-whisper
and returns the text for review before you send it as chat. Ollama handles chat,
feedback rewriting and document embeddings.

## One-time setup

Setup downloads the model from Hugging Face. [Systran/faster-whisper-base.en model card](https://huggingface.co/Systran/faster-whisper-base.en)

For the prebuilt Docker release, configure `.env` in the extracted folder,
then run this command there to save the model in the speech volume.

```shell
docker compose -f compose.images.yaml run --rm model-setup
```

For a source installation, run these commands from the repository root using
the project's Python virtual environment.

```powershell
.\venv\Scripts\python.exe -m pip install -r backend/requirements.txt
.\venv\Scripts\python.exe backend/prepare_stt.py
```

The backend requirements include `faster-whisper==1.2.1`. By default,
`prepare_stt.py` saves the model in `.models/whisper-base.en`. For an offline
source installation, copy the complete model folder and install the dependencies
in advance. Transcription reads only local files (`local_files_only=True`)
and works offline without an API key.

Click the microphone to start recording and click it again to stop. Use HTTPS
when accessing the app from another computer on the LAN so the browser can
request microphone permission. Localhost also works during development.

## Configuration

Flask reads these settings from the existing root `.env` at startup:

| Setting | Default | Meaning |
|---|---|---|
| `STT_MODEL_PATH` | Repo `.models/whisper-base.en` | Local model directory; use an absolute path when overriding. |
| `STT_DEVICE` | `cpu` | CPU works without CUDA. GPU setup is optional and separate. |
| `STT_COMPUTE_TYPE` | `int8` | Low-memory CPU inference. |
| `STT_LANGUAGE` | `en` | English; `auto` enables detection with a multilingual model. |
| `STT_MAX_SECONDS` | `120` | Maximum decoded recording length. |

For another model, download it explicitly, then point `STT_MODEL_PATH` to the
output directory. For example:

```powershell
.\backend\venv\Scripts\python.exe backend/prepare_stt.py --model small.en --output .models/whisper-small.en
```

For multiple languages use `base` or `small` rather than the English-only `.en`
models. Larger models can improve accuracy but take more memory and time. Test
manufacturing names, numbers, background noise, and accents with the client's
actual microphone before choosing a deployment model.

## Checking it

- `GET http://localhost:5000/api/transcribe/health` reports local provider, model
  files, and whether the model has loaded. Loading is lazy on the first recording.
- Record: "What are the three basic steps of heat treatment of carbon steel?"
  Stop and confirm the text appears in the input before sending it.
- Silence should report that no speech was detected rather than invent a question.
- With the model files installed, speech recognition runs offline.
- API: multipart form field `audio`; success is `{ "text": "..." }`.

The upload limit is 25 MB, decoded duration is limited, and one transcription runs
at a time per Flask process. Empty/missing audio returns 400, invalid/silent audio
422, excessive size/duration 413, busy 429, and local setup/inference failures 503.
The proxy returns 502 if Flask is unreachable or times out. Audio formats are
decoded by bundled PyAV/FFmpeg libraries; no system FFmpeg installation is needed.
The app does not save recordings/transcripts. Flask can temporarily spool larger
multipart uploads on the local host while handling a request.

## Automated tests

```powershell
cd backend
.\venv\Scripts\python.exe -m pytest tests/test_local_stt.py -q -p no:cacheprovider
cd ../frontend
node --test tests/transcribe.test.cjs
.\node_modules\.bin\tsc.cmd --noEmit --incremental false
```

Unit tests use controlled model/decoder outputs; they verify API behavior, local
loading, and failure handling, not real microphone transcription quality.
