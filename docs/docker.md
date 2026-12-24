# Running LeanQA with Docker

Docker is the easiest way to run LeanQA on Windows, and a clean way anywhere: the image contains
Python, LeanQA, Chromium and all of Chromium's system libraries.

## Start

```sh
git clone https://github.com/faridmasoum/leanqa.git
cd leanqa
docker compose up -d
```

The first start builds the image: the web panel is built with Node.js in a first stage, then LeanQA
is installed on top of the official Playwright image. The result is about 4 GB. Open
<http://localhost:7878> when the container is healthy:

```sh
docker compose ps               # STATUS shows "healthy" after a few seconds
curl -s http://localhost:7878/api/health
# {"ok":true,"version":"0.2.0","active_runs":0}
```

Other commands:

```sh
docker compose logs -f                        # follow the logs
docker compose exec leanqa leanqa doctor      # check the setup inside the container
docker compose down                           # stop; data is kept in the leanqa-data volume
docker compose down -v                        # stop and delete all data
git pull && docker compose up -d --build      # update
```

## What the compose file sets up

| Setting | Why |
|---|---|
| `127.0.0.1:7878:7878` | The panel is reachable only from this computer. The panel has no login and can start browsers, so do not publish it on all interfaces. Change the host side with `LEANQA_HOST_PORT=7900 docker compose up -d`. |
| `leanqa-data:/data` | Named volume for the database, screenshots and visual baselines. |
| `${LEANQA_PROJECTS_DIR:-.}:/projects:ro` | The folder the panel's folder picker can open, read-only. |
| `env_file: .env` (optional) | Model keys and other settings. No error if the file is missing. |
| `host.docker.internal:host-gateway` | Lets the container reach apps running on your computer (needed on Linux; Docker Desktop has it built in). |
| `shm_size: 1gb` | Chromium needs more shared memory than Docker's 64 MB default. |
| `init: true`, `restart: unless-stopped` | Clean up browser processes; restart after a reboot. |

The image sets `LEANQA_HOST=0.0.0.0` (inside the container only), `LEANQA_HEADLESS=true`,
`LEANQA_HOME=/data`, `LEANQA_PROJECTS_ROOT=/projects` and `LEANQA_OPEN_BROWSER=false`, and runs as the
non-root user `pwuser`. Do not put `LEANQA_HOST` or `LEANQA_HOME` in the `.env` you pass to the
container, or the container will listen on the wrong address or write outside the volume.

## Testing apps that run on your computer

Inside the container, `localhost` is the container itself. Use `host.docker.internal` instead:

```text
http://localhost:3000   ->   http://host.docker.internal:3000
```

From the command line inside the container (this is a real run against the demo site on the host):

```sh
docker compose exec leanqa leanqa run http://host.docker.internal:8765 --goal "broken links" --yes
```

```text
Explore the site: links, images
    medium   Link is broken (404): http://host.docker.internal:8765/sale
    medium   Broken image: hero-missing.png
    medium   Console error: Failed to initialise analytics: missing key
    high     Server error 500 on GET http://host.docker.internal:8765/api/items
    ...
FAILED  2/2 scenarios, 7 pages, 6 issues, 6s. AI: 0 calls, $0.0000.
```

On **Linux**, the app must listen on an address the container can reach. Apps that listen only on
`127.0.0.1` are not reachable through `host.docker.internal`; start them on `0.0.0.0` (for example
`npm run dev -- --host 0.0.0.0`, `python manage.py runserver 0.0.0.0:8000`). Docker Desktop on macOS
and Windows forwards to the host's loopback, so this is usually not needed there.

Apps on the internet or on your network can be tested by their normal URL.

## Giving the panel your code

Point `LEANQA_PROJECTS_DIR` at the folder that contains your projects:

```sh
LEANQA_PROJECTS_DIR=$HOME/code docker compose up -d
```

The folder picker then shows `/projects`, which is your `~/code`, read-only. LeanQA reads the code to
find the stack, routes and existing tests, and to translate browser tests into scenarios.

## Limits in Docker

- **LeanQA in this container cannot start your app.** A project's start command would run inside the
  container, which has neither your app's runtime nor Docker, and the code is mounted read-only. Start
  the app yourself on the host and give the project its `host.docker.internal` URL. (LeanQA installed on
  the host *can* start a project's own Docker Compose services; see "Projects that run in Docker" below.)
- **The browser is headless.** You cannot watch a Chromium window, but the panel's live view streams
  what the browser shows.
- **`localhost` URLs mean the container**, see above.
- The image is large (about 4 GB) because it is based on the official Playwright image, which also
  includes Firefox and WebKit.

## Projects that run in Docker

When LeanQA runs on your machine (not in this container) and a project has a `docker-compose.yml` /
`compose.yaml`, it reads the compose file to find where the app answers:

- It takes the host port of the **web** service: a proxy image (nginx, Caddy, Apache, Traefik) or a service
  that publishes a web port. Databases, caches, admin tools (pgAdmin, phpMyAdmin), debugger ports (Xdebug
  9003, Node 9229) and Vite/webpack asset servers are never used as the app's URL.
- `${VAR:-default}` in ports is resolved from `.env`, and `APP_URL` (or `FRONTEND_URL`, `SITE_URL`, ...) is
  used as evidence. When `APP_URL` and a web service agree, the choice is marked *high* confidence.
- Before a run it checks that the app itself answers. If the services are down it asks permission and
  runs `docker compose up -d`, then waits until the URL answers (up to `start_timeout_s`, default
  600 seconds for compose because images may need building). If a service exits while starting, its logs are shown.
- If a port the compose file needs is held by a container of **another** project, it says which one and
  asks before stopping it. That container is started again after the run.
- Services LeanQA started are stopped (`docker compose stop`, not `down`, so volumes stay) after the run
  unless the project setting `keep_app_running` is on.

`leanqa analyze <folder>` prints the chosen URL with the reasons, and the ports it ruled out.

## Using a local model from Docker

Ollama or LM Studio on the host is reachable at `host.docker.internal`, for example in `.env`:

```sh
LEANQA_TEXT_MODEL=qwen2.5:7b
LEANQA_TEXT_BASE_URL=http://host.docker.internal:11434/v1
LEANQA_TEXT_PRICE_IN=0
LEANQA_TEXT_PRICE_OUT=0
```

Ollama listens on `127.0.0.1` by default; on Linux set `OLLAMA_HOST=0.0.0.0` so the container can
reach it.

## Building the image yourself

```sh
docker build -t leanqa .
docker run --rm -p 127.0.0.1:7878:7878 -v leanqa-data:/data --shm-size=1g \
  --add-host=host.docker.internal:host-gateway leanqa
```

The Playwright version is a build argument (`--build-arg PLAYWRIGHT_VERSION=...`). It selects both the
base image and the Python package, which must match.

## Troubleshooting

| Problem | Fix |
|---|---|
| `host 'x' is not allowed; set LEANQA_ALLOWED_HOSTS` | You opened the panel by a name other than `localhost` / `127.0.0.1`. Use `localhost`, or add the name: `environment: [LEANQA_ALLOWED_HOSTS=myname]` in the compose file. |
| "nothing answers at http://localhost:3000" | Use `http://host.docker.internal:3000` (see above). |
| Works on Mac, not on Linux | The app listens on `127.0.0.1`; start it on `0.0.0.0`. Check that `extra_hosts` is still in the compose file. |
| Browser crashes, pages render blank | Keep `shm_size: 1gb` (or larger). |
| Port 7878 already in use | `LEANQA_HOST_PORT=7900 docker compose up -d`, then open <http://localhost:7900>. |
| The container stays "unhealthy" | `docker compose logs`; a common cause is a `.env` that sets `LEANQA_HOST` or `LEANQA_PORT`. |

More in [troubleshooting.md](troubleshooting.md).
