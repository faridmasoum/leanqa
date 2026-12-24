"""Where does the application answer? Reads compose files, .env URLs and start scripts, then ranks the candidates.

The first port found in a project is rarely the right one: a Laravel project's ``npm run dev`` is only Vite's
asset server, and the first port in a compose file is often a database or a debugger. This module collects
every candidate with the evidence behind it, discards asset servers and infrastructure, and ranks the rest.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

from .detect import read

COMPOSE_FILES = ("compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml")
OVERRIDE_FILES = ("compose.override.yaml", "compose.override.yml", "docker-compose.override.yaml",
                  "docker-compose.override.yml")
ENV_FILES = (".env", ".env.local", ".env.development", ".env.development.local")
URL_KEYS = ("APP_URL", "FRONTEND_URL", "SITE_URL", "BASE_URL", "PUBLIC_URL", "WEB_URL", "NEXTAUTH_URL",
            "NEXT_PUBLIC_SITE_URL", "NEXT_PUBLIC_APP_URL", "NEXT_PUBLIC_BASE_URL", "ORIGIN", "SERVER_URL")
ASSET_KEYS = ("VITE_DEV_SERVER_URL", "ASSET_URL", "MIX_HMR_URL")

PROXY_IMAGES = ("nginx", "caddy", "httpd", "apache", "traefik", "haproxy", "openresty", "envoy")
INFRA_IMAGES = (
    "postgres", "mysql", "mariadb", "mongo", "redis", "valkey", "memcached", "rabbitmq", "kafka", "zookeeper",
    "elasticsearch", "opensearch", "meilisearch", "typesense", "minio", "mailhog", "mailpit", "mailcatcher",
    "pgadmin", "phpmyadmin", "adminer", "mongo-express", "redis-commander", "selenium", "localstack", "clickhouse",
    "influxdb", "grafana", "prometheus", "jaeger", "zipkin", "sentry", "keycloak", "vault", "consul", "etcd",
    "soketi", "centrifugo", "qdrant", "weaviate", "chroma", "ollama", "cassandra", "neo4j", "couchdb", "nats",
)
INFRA_PORTS = {5432, 3306, 6379, 27017, 9003, 9229, 5672, 15672, 9200, 9300, 11211, 1025, 8025, 1080, 2181, 9092,
               6380, 5433, 33060, 4566, 7700, 8108, 9000, 9001, 6333, 8983, 9042, 7474, 7687, 5984, 4222, 6001}
WEB_CONTAINER_PORTS = {80, 443, 8080, 8000, 3000, 5000, 4000, 8888, 4200, 4321, 8081, 1323, 8501, 6543}
VITE_PLACEHOLDER = "This is the Vite development server that provides Hot Module Replacement"
BACKEND_FRAMEWORKS = {"Laravel", "Symfony", "CodeIgniter", "CakePHP", "Django", "Ruby on Rails", "Phoenix",
                      "Spring Boot", "ASP.NET Core", "Flask", "FastAPI"}


# --- .env ------------------------------------------------------------------------
def read_env(root: Path) -> dict[str, str]:
    """``KEY=value`` pairs from the usual .env files; later files win, like most frameworks do."""
    values: dict[str, str] = {}
    for name in ENV_FILES:
        for line in read(root / name).splitlines():
            match = re.match(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$", line)
            if not match:
                continue
            value = match.group(2)
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            elif " #" in value:
                value = value.split(" #", 1)[0].rstrip()
            values[match.group(1)] = value
    return values


def interpolate(text: str, env: dict[str, str]) -> str:
    """Resolve ``${VAR}``, ``${VAR:-default}``, ``${VAR-default}`` and ``$VAR`` the way compose does."""
    def replace(match: re.Match[str]) -> str:
        name, op, default = match.group(1) or match.group(4), match.group(2), match.group(3) or ""
        value = env.get(name)
        if op == ":-" and not value:
            return default
        if op == "-" and value is None:
            return default
        return value or ""
    return re.sub(r"\$\{(\w+)(?:(:?-)([^}]*))?\}|\$(\w+)", replace, text)


def _port_of(url: str) -> int | None:
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    try:
        return parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        return None


def is_local_host(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return host in ("localhost", "127.0.0.1", "0.0.0.0", "::1", "host.docker.internal") or host.endswith(
        (".localhost", ".test", ".local"))


def url_hints(env: dict[str, str]) -> list[dict[str, Any]]:
    """URLs the project says it is reachable at (``APP_URL`` and friends)."""
    hints = []
    for key in URL_KEYS:
        value = env.get(key, "")
        port = _port_of(value)
        if port and is_local_host(value):
            hints.append({"key": key, "url": value.rstrip("/"), "port": port})
    return hints


def asset_ports(env: dict[str, str]) -> dict[int, str]:
    out: dict[int, str] = {}
    for key in ASSET_KEYS:
        port = _port_of(env.get(key, ""))
        if port:
            out[port] = f".env {key}"
    return out


# --- compose -----------------------------------------------------------------------
def compose_files(root: Path) -> list[str]:
    """The files ``docker compose`` reads by default: the first main file plus its override."""
    main = next((name for name in COMPOSE_FILES if (root / name).is_file()), None)
    if main is None:
        return []
    override = next((name for name in OVERRIDE_FILES if (root / name).is_file()), None)
    return [main, override] if override else [main]


def _parse_port(item: Any, env: dict[str, str]) -> dict[str, Any] | None:
    """One ``ports:`` entry, short (``"127.0.0.1:8080:80/tcp"``) or long (``{published: 8080, target: 80}``)."""
    if isinstance(item, dict):
        target = item.get("target")
        published = item.get("published")
        host_ip = str(item.get("host_ip") or "")
        if target is None or published in (None, ""):
            return None
        try:
            return {"host": int(str(interpolate(str(published), env)).split("-")[0]),
                    "container": int(str(target).split("-")[0]), "ip": host_ip}
        except ValueError:
            return None
    text = interpolate(str(item), env).strip().split("/")[0]
    parts = text.rsplit(":", 2) if not text.startswith("[") else re.split(r"(?<=\]):", text, maxsplit=1)
    if text.startswith("["):  # [::1]:8080:80
        ip, rest = parts[0], parts[1] if len(parts) > 1 else ""
        parts = [ip, *rest.split(":")]
    try:
        if len(parts) == 3:
            return {"ip": parts[0], "host": int(parts[1].split("-")[0]), "container": int(parts[2].split("-")[0])}
        if len(parts) == 2:
            return {"ip": "", "host": int(parts[0].split("-")[0]), "container": int(parts[1].split("-")[0])}
    except ValueError:
        return None
    return None  # "80" alone publishes on a random port: not useful as a base URL


def _merge(base: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        elif isinstance(value, list) and isinstance(out.get(key), list) and key == "ports":
            out[key] = out[key] + value
        else:
            out[key] = value
    return out


def parse_compose(root: Path, env: dict[str, str]) -> dict[str, Any] | None:
    files = compose_files(root)
    if not files:
        return None
    merged: dict[str, Any] = {}
    for name in files:
        try:
            data = yaml.safe_load(read(root / name)) or {}
        except yaml.YAMLError:
            continue
        if isinstance(data, dict) and isinstance(data.get("services"), dict):
            merged = _merge(merged, {"services": data["services"]})
    services = []
    for name, spec in (merged.get("services") or {}).items():
        if not isinstance(spec, dict):
            continue
        ports = [p for p in (_parse_port(item, env) for item in spec.get("ports") or []) if p]
        command = spec.get("command") or ""
        if isinstance(command, list):
            command = " ".join(str(c) for c in command)
        services.append({
            "name": str(name), "image": interpolate(str(spec.get("image") or ""), env),
            "build": bool(spec.get("build")), "command": interpolate(str(command), env), "ports": ports,
            "container_name": str(spec.get("container_name") or ""),
            "profiles": list(spec.get("profiles") or []),
        })
    return {"files": files, "services": services}


def classify_service(service: dict[str, Any], *, vite_is_assets: bool) -> str:
    """``web``, ``assets`` or ``infra`` (databases, caches, admin tools, debuggers)."""
    image = service["image"].lower().split("@")[0]
    image_name = image.split("/")[-1].split(":")[0]
    name = service["name"].lower()
    if any(image_name.startswith(i) or image_name == i for i in INFRA_IMAGES):
        return "infra"
    if vite_is_assets and ("vite" in name or "vite" in service["command"].lower() or "npm run dev" in service["command"]):
        return "assets"
    if any(image_name.startswith(p) for p in PROXY_IMAGES):
        return "web"
    if not service["ports"]:
        return "infra" if not service["build"] else "web"
    if all(p["container"] in INFRA_PORTS and p["container"] not in WEB_CONTAINER_PORTS for p in service["ports"]):
        return "infra"
    return "web"


# --- ranking ---------------------------------------------------------------------------
def _confidence(score: int) -> str:
    return "high" if score >= 80 else "medium" if score >= 55 else "low"


def rank_targets(root: Path, frameworks: list[str], starts: list[dict[str, Any]],
                 node_deps: set[str]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Return the start candidates (best first) and a ``runtime`` summary with the evidence."""
    env = read_env(root)
    hints = url_hints(env)
    hint_ports = {h["port"]: h for h in hints}
    assets = asset_ports(env)
    backend = [f for f in frameworks if f in BACKEND_FRAMEWORKS]
    vite_is_assets = bool(backend) and bool(node_deps & {"laravel-vite-plugin", "vite-plugin-symfony",
                                                         "vite_ruby", "vite-plugin-ruby", "django-vite"})
    compose = parse_compose(root, env)
    candidates: list[dict[str, Any]] = []
    asset_commands: dict[int, str] = {}  # port -> the command that starts that asset server on this machine

    for start in starts:
        cand = dict(start)
        cand.setdefault("kind", "command")
        evidence = [f"start command from {start['source']}"]
        score = 40
        command = start["command"]
        is_node = bool(re.search(r"\b(npm|pnpm|yarn|bun)\b", command))
        if is_node and vite_is_assets:
            assets.setdefault(start["port"], f"{start['source']} (Vite only serves assets for {backend[0]})")
            asset_commands.setdefault(start["port"], command)
            continue
        if start["port"] in assets:
            continue
        if start["port"] in hint_ports:
            score += 35
            evidence.append(f"{hint_ports[start['port']]['key']} in .env points to port {start['port']}")
        elif hints and not is_node:
            # The backend's own server: use the port the project says it lives on.
            hint = hints[0]
            if "artisan serve" in command:
                cand["command"] = re.sub(r"--port=\d+", f"--port={hint['port']}", command)
                cand["port"] = hint["port"]
                score += 25
                evidence.append(f"{hint['key']} in .env says port {hint['port']}")
        elif hints:
            score -= 10
            evidence.append(f".env {hints[0]['key']} names port {hints[0]['port']}, not {start['port']}")
        if backend and is_node:
            score -= 10  # a JS dev server next to a server-side framework is usually not the app itself
        cand["score"], cand["evidence"] = score, evidence
        candidates.append(cand)

    services_summary = []
    if compose:
        for service in compose["services"]:
            role = classify_service(service, vite_is_assets=vite_is_assets)
            services_summary.append({"name": service["name"], "role": role,
                                     "ports": [f"{p['host']}:{p['container']}" for p in service["ports"]]})
            if role == "assets":
                for p in service["ports"]:
                    assets.setdefault(p["host"], f"compose service “{service['name']}” (Vite assets)")
            if role != "web" or service["profiles"]:
                continue
            for port in service["ports"]:
                if port["container"] in INFRA_PORTS and port["container"] not in WEB_CONTAINER_PORTS:
                    continue
                if port["host"] in assets:
                    continue
                evidence = [f"{compose['files'][0]}: service “{service['name']}” publishes {port['host']}:{port['container']}"]
                score = 60
                if any(service["image"].lower().split("/")[-1].startswith(p) for p in PROXY_IMAGES):
                    score += 10
                    evidence.append(f"it is the {service['image'].split(':')[0]} web server")
                if port["container"] in (80, 443):
                    score += 5
                if port["host"] in hint_ports:
                    score += 30
                    evidence.append(f"{hint_ports[port['host']]['key']} in .env points to the same port")
                candidates.append({
                    "command": "docker compose up -d", "port": port["host"], "source": compose["files"][0],
                    "kind": "compose", "service": service["name"], "compose_files": compose["files"],
                    "score": score, "evidence": evidence,
                })

    known_ports = {c["port"] for c in candidates}
    for hint in hints:
        if hint["port"] not in known_ports and hint["port"] not in assets:
            candidates.append({"command": "", "port": hint["port"], "source": f".env {hint['key']}", "kind": "url",
                               "score": 45, "evidence": [f"{hint['key']} in .env is {hint['url']}"]})
            known_ports.add(hint["port"])

    if compose and not any(c["kind"] == "compose" for c in candidates) and not candidates:
        # Only infrastructure in compose and no other way to start: keep the old behaviour as a last resort.
        candidates.append({"command": "docker compose up -d", "port": 8080, "source": compose["files"][0],
                           "kind": "compose", "compose_files": compose["files"], "score": 10,
                           "evidence": ["the compose file publishes no web port; 8080 is a guess"]})

    candidates.sort(key=lambda c: -c["score"])
    deduped: list[dict[str, Any]] = []
    for cand in candidates:
        if any(d["port"] == cand["port"] and d["command"] == cand["command"] for d in deduped):
            continue
        hint = hint_ports.get(cand["port"])
        host = urlsplit(hint["url"]).hostname if hint else "localhost"
        scheme = urlsplit(hint["url"]).scheme if hint else "http"
        default = (scheme, cand["port"]) in (("http", 80), ("https", 443))  # APP_URL=http://localhost stays so
        cand["base_url"] = (f"{scheme}://{'localhost' if host in ('0.0.0.0', '::1') else host}"
                            + ("" if default else f":{cand['port']}"))
        cand["confidence"] = _confidence(cand["score"])
        deduped.append(cand)

    best = deduped[0] if deduped else None
    runtime = {
        "confidence": best["confidence"] if best else "none",
        "evidence": best["evidence"] if best else ["no start script, compose web service or APP_URL found"],
        "asset_servers": [{"port": p, "source": s, "command": asset_commands.get(p, "")}
                          for p, s in sorted(assets.items())],
        "url_hints": hints,
        "compose": {"files": compose["files"], "services": services_summary} if compose else None,
        "backend": backend[0] if backend else "",
        "source": "analysis",
    }
    return deduped, runtime


def looks_like_asset_server(body: str) -> bool:
    return VITE_PLACEHOLDER in body


_ASSET_TAG = re.compile(r"<(?:script|link)\b[^>]*?\b(?:src|href)\s*=\s*[\"']([^\"']+)[\"']", re.I)


def asset_refs(html: str, base_url: str) -> list[str]:
    """Scripts and stylesheets the page loads from *another local server*, e.g. Vite's dev server.

    Such a server is part of the app: when it is down the HTML arrives but nothing renders.
    """
    base = urlsplit(base_url)
    out: list[str] = []
    for ref in _ASSET_TAG.findall(html or ""):
        parts = urlsplit(ref)
        if parts.scheme not in ("http", "https") or not is_local_host(ref):
            continue
        if (parts.hostname, parts.port) == (base.hostname, base.port) or \
                ({parts.hostname, base.hostname} <= {"localhost", "127.0.0.1"} and parts.port == base.port):
            continue
        if ref not in out:
            out.append(ref)
    return out


def origin_of(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"
