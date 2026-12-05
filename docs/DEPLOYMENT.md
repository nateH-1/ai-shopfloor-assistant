# Host under your own domain with Caddy

Use `compose.caddy.yaml` with the existing `compose.yaml` to serve this app at
`https://assistant.example.com`. Caddy handles certificates, renewal, and HTTP to
HTTPS redirects. All requests go through Next.js, which forwards the appropriate
requests to Flask. This preserves the existing chat, document, and tab login
routes.

The commands below run from the repository root on a Linux server. Docker
Desktop can also run the containers; adapt the shell commands for your host.
To send users prebuilt images without the source checkout, use the
[image distribution guide](DISTRIBUTION.md).

## Prepare the server

- Install Docker Engine and Docker Compose **v2.24.4 or later**. The deployment
  override uses `!reset` to remove the local frontend and backend port mappings.
- Point the domain's DNS `A` record to the server. Add an `AAAA` record only if
  IPv6 also reaches that server.
- Allow inbound TCP ports **80 and 443**, including any router or cloud firewall
  rules. Allow UDP **443** for optional HTTP/3. These ports must be available for
  Caddy to bind. This setup assumes Caddy receives public traffic directly.
- Keep outbound internet access available for image builds, initial model
  downloads, and certificate issuance/renewal.

Use a single hostname such as `assistant.example.com`. The supplied configuration
does not set up wildcard domains or hosting under a URL path.

## Configure the installation

Keep an existing root `.env`. For a fresh installation, copy
`backend/.env.example` to `.env`, then set:

```dotenv
APP_DOMAIN=assistant.example.com
FLASK_SECRET_KEY=replace-with-a-long-random-secret
FLASK_URL=http://backend:5000
OLLAMA_BASE_URL=http://host.docker.internal:11434
OLLAMA_MODEL=qwen2.5:7b
OLLAMA_EMBEDDING_MODEL=nomic-embed-text:v1.5
```

`APP_DOMAIN` must contain only the hostname, without `https://`, a port, or a
trailing slash. Generate a secret with `openssl rand -hex 32` and save it in
`.env`; keep it stable across deployments so existing login cookies remain valid.

The Caddy override sets `SESSION_COOKIE_SECURE=true` and sets the frontend's
`APP_ORIGIN` to `https://${APP_DOMAIN}`. `FLASK_URL` stays
`http://backend:5000` inside Docker. No separate public API domain or browser API
URL is needed.

### Choosing FLASK_URL

`FLASK_URL` is the base address **the Next.js server** uses to contact Flask.
It consists of a scheme, a reachable hostname or IP address, and Flask's listening
port. The supplied backend listens on port `5000`; do not append `/api` or `/chat`.

- **Docker Compose, with or without Caddy:** use `http://backend:5000` in the root
  `.env`. Docker registers the `backend` service name automatically on the
  Compose network. Users do not need to discover a container IP or buy another
  domain. Inside the frontend container, `localhost` would mean the frontend
  container itself.
- **Flask and Next.js started directly on the same computer:** use
  `http://localhost:5000` in `frontend/.env.local`, copied from
  `frontend/.env.local.example`. `start-dev.ps1` already supplies this default.
- **Flask on a separate machine:** use the address assigned to that backend by
  its administrator, for example `http://192.168.1.20:5000` or a private DNS name.
  Flask must listen on a reachable interface, and networking must permit access
  from the Next.js server. A server log saying `0.0.0.0:5000` means it listens on
  all interfaces; replace `0.0.0.0` with the machine's reachable address.

`APP_DOMAIN` is the hostname users visit in their browser, such as
`assistant.example.com`. `OLLAMA_BASE_URL` is where Flask reaches Ollama, usually
`http://host.docker.internal:11434` in this Docker setup. Neither replaces
`FLASK_URL`.

Compose reads the repository-root `.env` and passes `FLASK_URL` to the frontend
both during its build and at runtime. When running Next.js manually, it reads
`frontend/.env.local`; it does not automatically read the repository-root `.env`.
An existing `FLASK_URL` in the launching shell takes precedence over these files.
Restart the development server after changes. For source deployments, rebuild
the frontend with `up -d --build` using the same Compose files, because this
application's authentication rewrites are generated at build time. Distributed
prebuilt images use `http://backend:5000` and retain that fixed internal address.

To check the configured address from the running frontend container:

```shell
docker compose -f compose.yaml -f compose.caddy.yaml exec frontend node -e "fetch(process.env.FLASK_URL + '/api/health').then(async r => { console.log(r.status, await r.text()); process.exit(r.ok ? 0 : 1); }).catch(e => { console.error(e.message); process.exit(1); })"
```

For manual local development, open `http://localhost:5000/api/health`. A response
confirms connectivity; inspect `llm_error` and `ready` separately to determine
whether models and documents are ready. Docker's [service discovery
documentation](https://docs.docker.com/compose/how-tos/networking/) and Next.js's
[environment variable documentation](https://nextjs.org/docs/app/guides/environment-variables)
explain how these names and files are resolved.

### Ollama

Start Ollama on the host and download `qwen2.5:7b` for chat and
`nomic-embed-text:v1.5` for document embeddings.

```shell
ollama pull qwen2.5:7b
ollama pull nomic-embed-text:v1.5
```

For an existing database, retain its embedding model configuration. Changing the
embedding model is a separate data migration.

Compose maps `host.docker.internal` to the host gateway. On native Linux, Ollama
must listen on an interface reachable from the Docker bridge; its default
`127.0.0.1` listener is not reachable from containers. Configure the Ollama
service's `OLLAMA_HOST` accordingly, for example `0.0.0.0:11434`, and restart
Ollama. Limit access to port 11434 to the Docker network or other trusted clients
with the host firewall. For Ollama on another machine, set `OLLAMA_BASE_URL` to
its reachable private address. See Ollama's [server environment configuration
instructions](https://docs.ollama.com/faq#how-do-i-configure-ollama-server) for the
host-specific setup.

### Data and speech model

The existing Compose file uses these host folders directly:

- `chroma_db`: document vectors and feedback data.
- `knowledge_base`: uploaded documents and their registry.
- `backend/users_database`: SQLite accounts, settings, and tab sessions.
- `.models`: local speech model, mounted read-only during normal operation.

Keep the existing folders when upgrading or transferring an installation. The
deployment does not replace or re-ingest their contents. For a fresh installation,
create the folders before starting containers:

```shell
mkdir -p chroma_db knowledge_base backend/users_database .models
```

Missing folders cause startup to fail intentionally. Ensure Docker can read them
and can write to the three data folders.

For microphone input, the backend runs the English-only Whisper `base.en` model
locally with faster-whisper. To install it, use the backend image to download
`Systran/faster-whisper-base.en` from Hugging Face into `.models/whisper-base.en`
once. The setup command temporarily makes the model mount writable.

```shell
docker compose build backend
docker compose run --rm --no-deps --volume "$(pwd)/.models:/app/.models" backend python /app/backend/prepare_stt.py
```

Speech inference uses the downloaded files locally. See [local speech
setup](LOCAL_SPEECH.md) for model details. Upload documents through the app if this
is a new document database.

### First administrator

For a fresh account database, register your intended **Admin** before exposing
the installation publicly: the first Admin registration is automatically
verified. Start the local deployment with `docker compose up -d --build` and
access it through an SSH tunnel from your own computer:

```shell
ssh -L 3000:127.0.0.1:3000 user@your-server
```

Open `http://localhost:3000`, register the Admin, then run `docker compose down`
on the server before proceeding. Leave `SESSION_COOKIE_SECURE` unset in `.env`
for this local setup; the public override enables it automatically. An existing
installation retains its admins in `backend/users_database`.

## Start the public deployment

Validate the configuration without printing its secrets, then build and start:

```shell
docker compose -f compose.yaml -f compose.caddy.yaml config --quiet
docker compose -f compose.yaml -f compose.caddy.yaml up -d --build
docker compose -f compose.yaml -f compose.caddy.yaml ps
docker compose -f compose.yaml -f compose.caddy.yaml logs --tail=100 caddy backend frontend
```

Open `https://assistant.example.com`. Caddy obtains the certificate once DNS and
network access are ready. Visiting the HTTP address should redirect to HTTPS.
Check login, document upload, chat, and microphone transcription in the browser.

Only Caddy publishes ports in this deployment. Flask and Next.js communicate over
the Compose network. Caddy preserves the public host and forwarded HTTPS scheme;
the configured app origin lets the frontend accept requests from that domain.

The backend runs a production WSGI server with one worker process and multiple
threads. Keep one backend replica and one worker: conversation memory, document
caches, and cleanup coordination currently live in that process.

## Updates and persistence

Use both Compose files for subsequent deployment commands:

```shell
# Rebuild after updating application code or Dockerfiles.
docker compose -f compose.yaml -f compose.caddy.yaml up -d --build

# Stop containers while retaining application data and certificates.
docker compose -f compose.yaml -f compose.caddy.yaml down
```

The host data folders survive container replacement. The `caddy_data` and
`caddy_config` named volumes preserve Caddy's certificate and configuration state;
retain these volumes and use the same Compose project name/directory on updates.
Do not use `down -v` when retaining certificate storage. Back up the application
folders and `.env`, stopping the app first for a consistent database copy.

After changing `APP_DOMAIN` or runtime environment settings, run `up -d` with both
files again to recreate affected containers. Changing `FLASK_URL` also requires
`--build` for the source deployment. A plain `restart` does not load new environment
values. Keep DNS pointed at the server for certificate renewals.

## Troubleshooting

- **Certificate errors:** Check Caddy logs, DNS `A`/`AAAA` records, and inbound
  TCP 80/443. Remove an incorrect `AAAA` record or fix IPv6 routing. The hostname
  must reach this server, and another web server must not occupy the same ports.
- **403 on chat or transcription:** Use the exact HTTPS hostname in
  `APP_DOMAIN`. Recreate the frontend with both Compose files after changing it;
  `APP_ORIGIN` must match the browser origin.
- **Login does not persist:** Use HTTPS for the public deployment and keep
  `FLASK_SECRET_KEY` stable. The public configuration's secure cookies are
  intended for the domain, not direct HTTP access to a container.
- **Ollama unavailable or chat not ready:** Check the configured URL, listener,
  firewall, and installed model names. `localhost` inside the backend container
  refers to that container. A healthy backend container does not guarantee
  models or documents are ready; inspect the backend health response:

  ```shell
  docker compose -f compose.yaml -f compose.caddy.yaml exec backend python -c "import urllib.request; print(urllib.request.urlopen('http://localhost:5000/api/health').read().decode())"
  ```

- **Speech unavailable:** Verify `.models/whisper-base.en` contains the downloaded
  model files. The browser also needs HTTPS and microphone permission.
- **Missing bind source or write errors:** Check the four host folders above and
  Docker's access to them. Preserve existing data when correcting their paths.

For background, see Caddy's [automatic HTTPS
requirements](https://caddyserver.com/docs/automatic-https) and Docker's
[Compose file merging](https://docs.docker.com/compose/how-tos/multiple-compose-files/merge/).
