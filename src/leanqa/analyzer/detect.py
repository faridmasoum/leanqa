"""Work out what a project is made of by reading its files. No AI, no code execution."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "vendor", "dist", "build", "out", "target", ".next", ".nuxt",
    ".svelte-kit", ".output", ".venv", "venv", "env", "__pycache__", ".tox", ".mypy_cache", ".pytest_cache",
    ".ruff_cache", "coverage", ".idea", ".vscode", ".gradle", "bin", "obj", ".dart_tool", "Pods", ".terraform",
    "bower_components", ".cache", "tmp", "logs", ".angular", ".turbo", "storage", "public/build", "site-packages",
}
MAX_FILES = 6000
MAX_BYTES = 400_000

LANGUAGES = {
    ".py": "Python", ".js": "JavaScript", ".mjs": "JavaScript", ".cjs": "JavaScript", ".jsx": "JavaScript",
    ".ts": "TypeScript", ".tsx": "TypeScript", ".vue": "Vue", ".svelte": "Svelte", ".astro": "Astro",
    ".go": "Go", ".rb": "Ruby", ".php": "PHP", ".java": "Java", ".kt": "Kotlin", ".kts": "Kotlin",
    ".cs": "C#", ".rs": "Rust", ".swift": "Swift", ".dart": "Dart", ".ex": "Elixir", ".exs": "Elixir",
    ".scala": "Scala", ".c": "C", ".h": "C", ".cpp": "C++", ".cc": "C++", ".hpp": "C++", ".lua": "Lua",
    ".pl": "Perl", ".r": "R", ".clj": "Clojure", ".erl": "Erlang", ".hs": "Haskell", ".fs": "F#",
    ".groovy": "Groovy", ".html": "HTML", ".htm": "HTML", ".css": "CSS", ".scss": "CSS", ".sass": "CSS",
    ".less": "CSS", ".sql": "SQL", ".sh": "Shell", ".blade.php": "Blade", ".erb": "ERB", ".twig": "Twig",
    ".razor": "Razor", ".cshtml": "Razor", ".jsp": "JSP", ".ejs": "EJS", ".hbs": "Handlebars", ".pug": "Pug",
}
MARKUP = {"HTML", "CSS", "SQL", "Shell"}

NODE_FRAMEWORKS = {
    "next": ("Next.js", 3000), "nuxt": ("Nuxt", 3000), "@angular/core": ("Angular", 4200),
    "@sveltejs/kit": ("SvelteKit", 5173), "astro": ("Astro", 4321), "@remix-run/react": ("Remix", 3000),
    "gatsby": ("Gatsby", 8000), "react-scripts": ("Create React App", 3000), "vite": ("Vite", 5173),
    "vue": ("Vue", 5173), "react": ("React", 3000), "svelte": ("Svelte", 5173), "solid-js": ("Solid", 3000),
    "@nestjs/core": ("NestJS", 3000), "express": ("Express", 3000), "fastify": ("Fastify", 3000),
    "koa": ("Koa", 3000), "hono": ("Hono", 3000), "@hapi/hapi": ("hapi", 3000), "ember-source": ("Ember", 4200),
    "@docusaurus/core": ("Docusaurus", 3000), "@11ty/eleventy": ("Eleventy", 8080),
}
NODE_TESTS = {
    "@playwright/test": "Playwright", "playwright": "Playwright", "cypress": "Cypress", "webdriverio": "WebdriverIO",
    "@wdio/cli": "WebdriverIO", "puppeteer": "Puppeteer", "selenium-webdriver": "Selenium", "testcafe": "TestCafe",
    "nightwatch": "Nightwatch", "jest": "Jest", "vitest": "Vitest", "mocha": "Mocha", "jasmine": "Jasmine",
    "@testing-library/react": "Testing Library", "karma": "Karma", "ava": "AVA",
}
PY_FRAMEWORKS = {"django": ("Django", 8000), "flask": ("Flask", 5000), "fastapi": ("FastAPI", 8000),
                 "starlette": ("Starlette", 8000), "streamlit": ("Streamlit", 8501), "tornado": ("Tornado", 8888),
                 "aiohttp": ("aiohttp", 8080), "sanic": ("Sanic", 8000), "litestar": ("Litestar", 8000),
                 "pyramid": ("Pyramid", 6543), "bottle": ("Bottle", 8080), "reflex": ("Reflex", 3000)}
PY_TESTS = {"pytest": "pytest", "playwright": "Playwright", "selenium": "Selenium", "robotframework": "Robot Framework",
            "behave": "behave", "nose2": "nose2", "splinter": "Splinter"}
OTHER_MARKERS: list[tuple[str, str, str, int]] = [
    # (file, text that must appear, framework, default port)
    ("composer.json", "laravel/framework", "Laravel", 8000), ("composer.json", "symfony/", "Symfony", 8000),
    ("composer.json", "codeigniter", "CodeIgniter", 8080), ("composer.json", "cakephp", "CakePHP", 8765),
    ("Gemfile", "rails", "Ruby on Rails", 3000), ("Gemfile", "sinatra", "Sinatra", 4567),
    ("go.mod", "gin-gonic/gin", "Gin", 8080), ("go.mod", "labstack/echo", "Echo", 1323),
    ("go.mod", "go-chi/chi", "chi", 8080), ("go.mod", "gofiber/fiber", "Fiber", 3000),
    ("go.mod", "gorilla/mux", "gorilla/mux", 8080),
    ("pom.xml", "spring-boot", "Spring Boot", 8080), ("build.gradle", "spring-boot", "Spring Boot", 8080),
    ("build.gradle.kts", "spring-boot", "Spring Boot", 8080), ("build.gradle.kts", "io.ktor", "Ktor", 8080),
    ("pom.xml", "quarkus", "Quarkus", 8080), ("pom.xml", "micronaut", "Micronaut", 8080),
    ("Cargo.toml", "actix-web", "Actix Web", 8080), ("Cargo.toml", "axum", "Axum", 3000),
    ("Cargo.toml", "rocket", "Rocket", 8000), ("mix.exs", "phoenix", "Phoenix", 4000),
    ("pubspec.yaml", "flutter", "Flutter", 8080), ("build.sbt", "play", "Play", 9000),
]
OTHER_TESTS: list[tuple[str, str, str]] = [
    ("composer.json", "phpunit", "PHPUnit"), ("composer.json", "pestphp", "Pest"),
    ("composer.json", "laravel/dusk", "Laravel Dusk"), ("Gemfile", "rspec", "RSpec"),
    ("Gemfile", "capybara", "Capybara"), ("Gemfile", "minitest", "Minitest"), ("pom.xml", "selenium", "Selenium"),
    ("pom.xml", "junit", "JUnit"), ("build.gradle", "junit", "JUnit"), ("build.gradle", "selenium", "Selenium"),
    ("pom.xml", "cucumber", "Cucumber"), ("pom.xml", "playwright", "Playwright"),
]


def walk(root: Path) -> Iterator[Path]:
    """Yield project files, skipping dependencies, build output and anything huge."""
    count = 0
    for directory, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".") or d in (".github",)]
        for name in filenames:
            path = Path(directory) / name
            try:
                if path.is_symlink() or path.stat().st_size > MAX_BYTES:
                    continue
            except OSError:
                continue
            yield path
            count += 1
            if count >= MAX_FILES:
                return


def read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def language_of(path: Path) -> str | None:
    name = path.name.lower()
    if name.endswith(".blade.php"):
        return "Blade"
    return LANGUAGES.get(path.suffix.lower())


def _json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(read(path) or "{}")
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {}


def _package_manager(root: Path) -> str:
    for lock, name in (("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "yarn"), ("bun.lockb", "bun"), ("bun.lock", "bun")):
        if (root / lock).exists():
            return name
    return "npm"


def _script_port(script: str) -> int | None:
    match = re.search(r"(?:--port[= ]|-p[= ]|PORT=)(\d{2,5})", script)
    if match is None:  # e.g. "python server.py 8765" or "http-server -p8080"
        match = re.search(r"(?:^|[\s=:])(\d{4,5})(?:\s|$)", script)
    return int(match.group(1)) if match else None


def _env_port(root: Path) -> int | None:
    for name in (".env", ".env.local", ".env.development"):
        match = re.search(r"^\s*(?:PORT|APP_PORT|SERVER_PORT)\s*=\s*(\d{2,5})", read(root / name), re.M)
        if match:
            return int(match.group(1))
    return None


def _python_requirements(root: Path) -> str:
    chunks = [read(root / name) for name in ("pyproject.toml", "Pipfile", "setup.py", "setup.cfg")]
    chunks += [read(p) for p in root.glob("requirements*.txt")]
    chunks += [read(p) for p in (root / "requirements").glob("*.txt")] if (root / "requirements").is_dir() else []
    return "\n".join(chunks).lower()


def detect(root: Path, files: list[Path]) -> dict[str, Any]:
    """Languages, frameworks, test tools and how to start the project."""
    languages: dict[str, int] = {}
    for path in files:
        language = language_of(path)
        if language:
            languages[language] = languages.get(language, 0) + 1
    languages = dict(sorted(languages.items(), key=lambda item: (item[0] in MARKUP, -item[1])))

    frameworks: list[str] = []
    tests: list[str] = []
    starts: list[dict[str, Any]] = []
    node_deps: set[str] = set()
    env_port = _env_port(root)

    def add(items: list[str], name: str) -> None:
        if name not in items:
            items.append(name)

    # Node projects, including the common "frontend/" and "client/" sub-folder layout.
    package_dirs = [root] + [d for d in sorted(root.iterdir()) if d.is_dir() and d.name not in SKIP_DIRS
                             and not d.name.startswith(".") and (d / "package.json").exists()][:6]
    for directory in package_dirs:
        package = _json(directory / "package.json")
        if not package:
            continue
        deps = {**package.get("dependencies", {}), **package.get("devDependencies", {})}
        node_deps.update(deps)
        port = None
        for dep, (name, default_port) in NODE_FRAMEWORKS.items():
            if dep in deps:
                add(frameworks, name)
                port = port or default_port
        for dep, name in NODE_TESTS.items():
            if dep in deps:
                add(tests, name)
        scripts = package.get("scripts") or {}
        manager = _package_manager(directory)
        prefix = "" if directory == root else f"cd {directory.name} && "
        for script in ("dev", "start", "serve", "develop"):
            if script in scripts:
                run = f"{manager} run {script}" if script != "start" or manager != "npm" else "npm start"
                final_port = _script_port(str(scripts[script])) or env_port or port or 3000
                starts.append({"command": prefix + run, "port": final_port,
                               "source": f"{directory.relative_to(root) / 'package.json'} script “{script}”"})
                break

    requirements = _python_requirements(root)
    for dep, (name, _port) in PY_FRAMEWORKS.items():
        if re.search(rf"(^|[\s\"'\[,]){re.escape(dep)}([\s\"'\]=<>~!,\[]|$)", requirements, re.M):
            add(frameworks, name)
    for dep, name in PY_TESTS.items():
        if re.search(rf"(^|[\s\"'\[,-]){re.escape(dep)}([\s\"'\]=<>~!,\[-]|$)", requirements, re.M):
            add(tests, name)
    if (root / "manage.py").exists():
        add(frameworks, "Django")
        starts.append({"command": f"python manage.py runserver {env_port or 8000}", "port": env_port or 8000,
                       "source": "manage.py"})
    elif "FastAPI" in frameworks or "Starlette" in frameworks or "Litestar" in frameworks:
        module = _find_python_app(root, files, r"=\s*(?:FastAPI|Starlette|Litestar)\(")
        if module:
            starts.append({"command": f"uvicorn {module} --port {env_port or 8000}", "port": env_port or 8000,
                           "source": "ASGI application"})
    elif "Flask" in frameworks:
        module = _find_python_app(root, files, r"=\s*Flask\(")
        app_arg = f" --app {module.split(':')[0]}" if module else ""
        starts.append({"command": f"flask{app_arg} run --port {env_port or 5000}", "port": env_port or 5000,
                       "source": "Flask application"})
    elif "Streamlit" in frameworks:
        entry = next((p for p in files if p.suffix == ".py" and "streamlit" in read(p)[:2000]), None)
        if entry:
            starts.append({"command": f"streamlit run {entry.relative_to(root)}", "port": 8501, "source": "Streamlit"})

    for marker, needle, name, _port in OTHER_MARKERS:
        if needle in read(root / marker).lower():
            add(frameworks, name)
    for marker, needle, name in OTHER_TESTS:
        if needle in read(root / marker).lower():
            add(tests, name)
    if any(p.suffix == ".csproj" and "Microsoft.NET.Sdk.Web" in read(p) for p in files):
        add(frameworks, "ASP.NET Core")
        starts.append({"command": "dotnet run", "port": env_port or 5000, "source": ".csproj"})
    if (root / "artisan").exists():
        starts.append({"command": f"php artisan serve --port={env_port or 8000}", "port": env_port or 8000, "source": "artisan"})
    if (root / "bin" / "rails").exists() or "Ruby on Rails" in frameworks:
        starts.append({"command": f"bin/rails server -p {env_port or 3000}", "port": env_port or 3000, "source": "Rails"})
    if "Spring Boot" in frameworks:
        runner = "./mvnw spring-boot:run" if (root / "mvnw").exists() else (
            "./gradlew bootRun" if (root / "gradlew").exists() else "mvn spring-boot:run")
        starts.append({"command": runner, "port": env_port or 8080, "source": "Spring Boot"})
    if (root / "go.mod").exists():
        starts.append({"command": "go run .", "port": env_port or 8080, "source": "go.mod"})
    if (root / "Cargo.toml").exists() and any(f in frameworks for f in ("Actix Web", "Axum", "Rocket")):
        starts.append({"command": "cargo run", "port": env_port or 8080, "source": "Cargo.toml"})
    if "Phoenix" in frameworks:
        starts.append({"command": "mix phx.server", "port": env_port or 4000, "source": "mix.exs"})

    from . import wordpress
    from .runtime import compose_files, rank_targets  # runtime reads files with this module's helpers

    wp = wordpress.detect(root, files)
    if wp is not None:
        # Served by a WordPress site, never by `npm start`: a package.json in a plugin or theme only builds its
        # scripts. Its address is the WordPress site's (wp-env: http://localhost:8888, or a Docker WordPress).
        add(frameworks, f"WordPress {wp['kind']}")
        starts = [s for s in starts if not re.search(r"\b(npm|pnpm|yarn|bun)\b", s["command"])]

    if not starts and not compose_files(root) and (root / "index.html").exists():
        add(frameworks, "Static site")
        starts.append({"command": "python3 -m http.server 8080", "port": 8080, "source": "index.html"})

    ranked, runtime = rank_targets(root, frameworks, starts, node_deps)
    result = {"languages": languages, "frameworks": frameworks, "test_frameworks": tests, "start": ranked,
              "runtime": runtime}
    if wp is not None:
        result["wordpress"] = {**wp, "assets": wordpress.assets_prefix(wp), "signin": wordpress.SIGNIN,
                               "wp_env": (root / ".wp-env.json").is_file()}
    return result


def _find_python_app(root: Path, files: list[Path], pattern: str) -> str | None:
    """Return ``package.module:variable`` for the first file that creates a web application object."""
    for path in sorted(files, key=lambda p: (len(p.parts), p.name not in ("main.py", "app.py"))):
        if path.suffix != ".py":
            continue
        match = re.search(rf"^(\w+)\s*{pattern}", read(path), re.M)
        if match:
            module = ".".join(path.relative_to(root).with_suffix("").parts)
            return f"{module}:{match.group(1)}"
    return None
