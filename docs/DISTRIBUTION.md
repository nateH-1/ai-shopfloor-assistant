# Distribute the app as Docker images

Yes: recipients can run prebuilt images without installing Python, Node.js, or
cloning the source repository. Send the images and a small configuration bundle.
An image is the packaged application; Docker creates running containers from it.

Installing Ollama alone is not sufficient. Recipients also need Docker, the two
Ollama models, an installation secret, and their documents. Microphone support
requires a separate local Whisper model. Public domain hosting additionally
requires DNS and reachable HTTPS ports. The steps below cover those requirements.

## Prepare a release

From the source repository, build the backend and frontend images. The frontend
must be built with the internal Flask URL shown here so its compiled login
rewrites agree with the recipient configuration:

```shell
docker compose build backend
docker compose build --build-arg FLASK_URL=http://backend:5000 frontend
docker pull caddy:2-alpine
docker image save --output shopfloor-images.tar shopfloor-assistant-backend:local shopfloor-assistant-frontend:local caddy:2-alpine
```

These commands assume the default image names. If you set `BACKEND_IMAGE` or
`FRONTEND_IMAGE` when building, use those tags in the save command and the supplied
environment template too. Versioned tags are useful for distributing updates.

Send this bundle, preserving the `docs` directory:

- `shopfloor-images.tar`
- `compose.images.yaml`
- `compose.caddy.yaml`
- `Caddyfile`
- `.env.images.example`
- `docs/DISTRIBUTION.md`
- `docs/DEPLOYMENT.md` and `docs/LOCAL_SPEECH.md` for additional setup details

The recipient does not need `compose.yaml`, Dockerfiles, or separate source
folders. The images contain application code and dependencies; containers do not
hide that code from their owner. The Docker build excludes local secrets,
accounts, documents, and model weights. Never include your actual `.env` or local
data folders in the release bundle.

Build Linux images for the recipient's CPU architecture. An ordinary local build
targets the builder's architecture; an `amd64` archive is not a native `arm64`
release. For another architecture, build and test a matching release with Docker
Buildx before sending it. Docker Desktop recipients must use Linux containers.

Instead of an archive, a publisher can push the two images to a container
registry and supply the corresponding versioned `BACKEND_IMAGE` and
`FRONTEND_IMAGE` values. Recipients then use `docker compose -f compose.images.yaml
pull` after configuring `.env`. The configuration files are still required.

Docker documents the archive workflow in [image
save](https://docs.docker.com/reference/cli/docker/image/save/) and [image
load](https://docs.docker.com/reference/cli/docker/image/load/).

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
4. Download the models into the host's Ollama installation:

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
5. Download the speech model once if microphone transcription is needed:

   ```shell
   docker compose -f compose.images.yaml run --rm model-setup
   ```

   This setup command writes the shared speech-model volume. Normal startup
   mounts it read-only and does not repeat the download. Without this step,
   text chat can work but microphone transcription reports missing model files.

No Flask URL needs to be found for this setup. `compose.images.yaml` sets
`FLASK_URL=http://backend:5000`: `backend` is the Docker service name and `5000`
is the Flask container's listening port. The frontend uses this address inside
Docker. Users open the frontend's browser address instead. The public domain
does not change this internal connection.

## Start locally and create the administrator

```shell
docker compose -f compose.images.yaml config --quiet
docker compose -f compose.images.yaml up -d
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
docker compose -f compose.images.yaml -f compose.caddy.yaml up -d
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
docker compose -f compose.images.yaml -f compose.caddy.yaml up -d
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
