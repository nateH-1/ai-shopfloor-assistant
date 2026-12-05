# Distribute the app as Docker images

Send `shopfloor-assistant.zip` to the recipient. It contains the frontend,
backend and Caddy images, the Compose files, a blank environment template and
`START-HERE.txt`. Recipients install Docker and Ollama, then follow that guide.
The chat, embedding and optional speech model weights are downloaded separately.

## Prepare a release

On the publisher's machine, use Python 3.8+, Docker CLI and Engine 28 or newer,
and Docker Buildx with Linux containers. From the repository root run

```shell
python scripts/package_release.py
```

Use `python3` if that is your Python command. The output is
`dist/shopfloor-assistant.zip`. The default target is the Docker server's
architecture. Use `--platform linux/amd64` for Intel/AMD hosts or
`--platform linux/arm64` for ARM hosts. Cross-platform builds require a builder
that supports the target. Send the ZIP built for the recipient's machine.

The publisher builds the frontend with `FLASK_URL=http://backend:5000` for its
login rewrites. The bundled Compose file uses the same address. Image tags
in `.env.images.example` match the archive. Allow disk space for both the
extracted image tar and the images loaded into Docker.

Once the workflow is on the default branch, you can run **Package Docker
release** under GitHub Actions to build a Linux amd64 bundle. The workflow
loads the exported images on the runner and exercises the HTTPS redirect,
frontend, login cookies and API routes through Caddy before uploading the
artifact. Download the artifact and send the
`shopfloor-assistant.zip` inside it.

The archive uses an explicit list of shareable files. Your local `.env`,
documents, databases and model weights stay on the publisher's machine. For
registry distribution, push versioned application images to your registry,
supply their tags in the environment template, then use
`docker compose -f compose.images.yaml pull` on the recipient's host.
For a public registry-based deployment, also run `docker pull caddy:2-alpine`.

## Recipient: one-time setup

1. Install and start Docker Desktop with Linux containers, or Docker Engine with
   Compose **v2.24.4 or newer**. Install and start Ollama on the same host.
2. Extract the bundle into a permanent folder and open a terminal there. Load
   the supplied images:

   ```shell
   docker image load --input shopfloor-images.tar
   ```

3. Copy `.env.images.example` to `.env`. Generate a signing secret and paste its
   output after `FLASK_SECRET_KEY=` in that file:

   ```shell
   docker run --rm shopfloor-assistant-backend:local python -c "import secrets; print(secrets.token_hex(32))"
   ```

   Keep this secret and `COMPOSE_PROJECT_NAME` unchanged on later updates. The
   image names in `.env` must match the images supplied by your publisher.
4. Use Ollama on the host to download `qwen2.5:7b` for chat and
   `nomic-embed-text:v1.5` for document embeddings.

   ```shell
   ollama pull qwen2.5:7b
   ollama pull nomic-embed-text:v1.5
   ```

   `OLLAMA_BASE_URL=http://host.docker.internal:11434` lets the backend reach
   Ollama on its Docker host. On native Linux, Ollama's default loopback listener
   is not reachable from the Docker bridge. Configure the Ollama service's
   `OLLAMA_HOST` to a reachable interface, for example `0.0.0.0:11434`, restart
   it, and restrict port 11434 to the Docker network or trusted clients. See the
   [Ollama instructions](DEPLOYMENT.md#ollama). If Ollama is on another machine,
   set its reachable private address instead. `localhost` inside a container
   means that container, not the host.
5. For microphone input, download the English-only Whisper `base.en` model
   (`Systran/faster-whisper-base.en` on Hugging Face). Run this once in the
   extracted folder.

   ```shell
   docker compose -f compose.images.yaml run --rm model-setup
   ```

   The command saves the model in the shared speech volume. The backend mounts
   it read-only and transcribes audio locally with faster-whisper. Text chat
   works independently of the speech model.

No Flask URL needs to be found for this setup. `compose.images.yaml` sets
`FLASK_URL=http://backend:5000`: `backend` is the Docker service name and `5000`
is the Flask container's listening port. The frontend uses this address inside
Docker. Users open the frontend's browser address instead. The public domain
does not change this internal connection.

## Start locally and create the administrator

```shell
docker compose -f compose.images.yaml config --quiet
docker compose -f compose.images.yaml up -d --pull never
docker compose -f compose.images.yaml ps
```

Open `http://localhost:3000`. For a remote server, connect with an SSH tunnel
first: `ssh -L 3000:127.0.0.1:3000 user@your-server`, then open the same address on
your computer. Leave `SESSION_COOKIE_SECURE` unset in `.env` for this local step.

Register your intended **Admin** before opening the application publicly. The
first Admin registration is automatically verified. Upload documents through the
app before asking document questions. A fresh installation has no accounts or
document collection contents from the publisher.

Docker creates persistent named volumes for accounts, documents, vectors, and
speech models automatically. This image-only configuration is intended for a
**fresh installation**. It does not automatically import the source checkout's
existing bind-mounted data. Continue using the original Compose setup for an
existing installation unless you intentionally migrate that data.

## Enable a public domain

Set `APP_DOMAIN=assistant.example.com` in `.env`. Point its DNS `A` record to the
server, and add an `AAAA` record only if IPv6 works. Allow inbound TCP **80 and
443** to Caddy; UDP **443** is optional for HTTP/3. Those host ports must be free.

Switch the same installation to Caddy with:

```shell
docker compose -f compose.images.yaml -f compose.caddy.yaml config --quiet
docker compose -f compose.images.yaml -f compose.caddy.yaml up -d --pull never
```

Open `https://assistant.example.com`. The override removes the local frontend
port mapping, sets secure cookies and the public app origin, and starts Caddy.
Caddy retains its certificates in named volumes. No application image rebuild
is needed when changing the domain. See the [deployment
guide](DEPLOYMENT.md) for certificate and connectivity troubleshooting; use
`compose.images.yaml` in place of `compose.yaml` for this installation, and omit
`--build`.

## Check, update, and stop

For a public deployment, inspect logs and the backend's model readiness:

```shell
docker compose -f compose.images.yaml -f compose.caddy.yaml logs --tail=100 caddy frontend backend
docker compose -f compose.images.yaml -f compose.caddy.yaml exec backend python -c "import urllib.request; print(urllib.request.urlopen('http://localhost:5000/api/health').read().decode())"
```

An HTTP health response means Flask is running. `ready` can still be false when
Ollama is unreachable, its chat model is missing, or no documents have been
uploaded. Verify a real document question and microphone recording after setup.
The host needs enough RAM, storage, and CPU/GPU capacity for the selected models;
Docker packaging does not remove those requirements.

For an archive update, load the new archive, adjust image tags in `.env` if the
publisher changed them, and recreate the containers:

```shell
docker image load --input shopfloor-images.tar
docker compose -f compose.images.yaml -f compose.caddy.yaml up -d --pull never
```

For registry updates, pull the configured images before running `up -d`. Keep the
same project name and environment file so the installation reuses its data and
signing secret. Do not change the embedding model for an existing vector store
without migrating that data. To stop while retaining all persistent data:

```shell
docker compose -f compose.images.yaml -f compose.caddy.yaml down
```

Omit `-f compose.caddy.yaml` for a localhost-only installation. Do not add `-v`
when retaining your data: that option deletes the named volumes. Back up the
volumes and `.env` separately; an image archive does not contain installation
data. Stop the app while taking a consistent database backup.
