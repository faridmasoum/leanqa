"""WordPress plugins and themes: what they add to a site, read from their PHP. No WordPress is run.

* A plugin is a folder with a PHP file whose header says ``Plugin Name:``; a theme has ``Theme Name:`` in
  ``style.css``. Either one is served by a WordPress site, never by ``npm start``: a ``package.json`` in a plugin
  only builds its scripts.
* ``add_menu_page`` / ``add_submenu_page`` (and the ``add_options_page`` family) are the admin pages the plugin adds:
  ``/wp-admin/admin.php?page=<slug>``, opened signed in with the capability they name.
* ``register_rest_route`` adds REST endpoints under ``/wp-json/``: listed as API routes, never opened as pages.
* ``add_shortcode`` names the shortcodes it renders on public pages.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .detect import read

PLUGIN_HEADER = re.compile(r"^[ \t/*#@]*Plugin Name:\s*(.+?)\s*$", re.M | re.I)
THEME_HEADER = re.compile(r"^[ \t/*#@]*Theme Name:\s*(.+?)\s*$", re.M | re.I)
# The admin page helpers: function -> (index of the capability, index of the slug, parent screen or None)
MENU_FUNCS = {
    "add_menu_page": (2, 3, None), "add_submenu_page": (3, 4, "parent"),
    "add_options_page": (2, 3, "options-general.php"), "add_management_page": (2, 3, "tools.php"),
    "add_theme_page": (2, 3, "themes.php"), "add_plugins_page": (2, 3, "plugins.php"),
    "add_users_page": (2, 3, "users.php"), "add_dashboard_page": (2, 3, "index.php"),
    "add_posts_page": (2, 3, "edit.php"), "add_media_page": (2, 3, "upload.php"),
    "add_pages_page": (2, 3, "edit.php?post_type=page"), "add_comments_page": (2, 3, "edit-comments.php"),
}
CALL = re.compile(r"\b(" + "|".join(MENU_FUNCS) + r"|register_rest_route|add_shortcode)\s*\(")
CONSTANT = re.compile(r"""(?:define\(\s*['"](\w+)['"]\s*,|const\s+(\w+)\s*=)\s*['"]([^'"]+)['"]""")
PROPERTY = re.compile(r"""(?:private|protected|public|var)\s+(?:static\s+)?(?:string\s+)?\$(\w+)\s*=\s*['"]([^'"]+)['"]""")
SIGNIN = {"login_url": "/wp-login.php", "identifier": "#user_login", "password": "#user_pass", "submit": "#wp-submit",
          "success": "#wpadminbar", "check_url": "/wp-admin/profile.php"}


def detect(root: Path, files: list[Path]) -> dict[str, Any] | None:
    """``{"kind": "plugin"|"theme"|"site", "name", "slug", "main"}`` when the folder is WordPress code."""
    for path in sorted((p for p in files if p.suffix.lower() == ".php" and len(p.relative_to(root).parts) <= 2),
                       key=lambda p: (len(p.parts), p.name)):
        match = PLUGIN_HEADER.search(read(path)[:8192])
        if match:
            slug = root.name if len(path.relative_to(root).parts) == 1 else path.parent.name
            return {"kind": "plugin", "name": match.group(1)[:120], "slug": slug,
                    "main": path.relative_to(root).as_posix()}
    style = root / "style.css"
    if style.is_file():
        match = THEME_HEADER.search(read(style)[:8192])
        if match:
            return {"kind": "theme", "name": match.group(1)[:120], "slug": root.name, "main": "style.css"}
    if (root / "wp-config.php").is_file() or (root / "wp-includes").is_dir():
        return {"kind": "site", "name": root.name, "slug": "", "main": ""}
    return None


def assets_prefix(info: dict[str, Any]) -> str:
    """Where the plugin's or theme's own scripts are served from: what ``scope.scripts`` names."""
    if info.get("kind") == "plugin" and info.get("slug"):
        return f"/wp-content/plugins/{info['slug']}/"
    if info.get("kind") == "theme" and info.get("slug"):
        return f"/wp-content/themes/{info['slug']}/"
    return ""


def routes(root: Path, files: list[Path], info: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    """The admin pages and REST routes the code registers, and its shortcodes."""
    php = [p for p in files if p.suffix.lower() == ".php" and not re.search(r"(^|/)(tests?|vendor)/",
                                                                              p.relative_to(root).as_posix())]
    names: dict[str, str] = {}
    texts = {}
    for path in php:
        text = read(path)
        texts[path] = text
        for match in CONSTANT.finditer(text):
            names[match.group(1) or match.group(2)] = match.group(3)
        for match in PROPERTY.finditer(text):
            names.setdefault("$" + match.group(1), match.group(2))
    out: list[dict[str, Any]] = []
    shortcodes: list[str] = []
    unread: list[str] = []
    seen: set[tuple[str, str]] = set()
    for path, text in texts.items():
        rel = path.relative_to(root).as_posix()
        local = dict(names)
        for found in LOCAL.finditer(text):  # $ns = 'chatomatic' . '/v1';  (a value the code sets from literals)
            value = _value(found.group(2), local)
            if value is not None:
                local["$" + found.group(1)] = value
        loops = _literal_loops(text)
        for match in CALL.finditer(text):
            func = match.group(1)
            args = split_args(text, match.end())
            if func == "add_shortcode":
                tag = _value(args[0], names) if args else None
                if tag and tag not in shortcodes:
                    shortcodes.append(tag)
                continue
            if func == "register_rest_route":
                if len(args) < 2:
                    continue
                # A route registered in a loop over a literal list (foreach (['session', 'turn'] as $r)) is one
                # route per value.
                rounds = [local]
                for start, end, var, values in loops:
                    if start < match.start() < end and any(f"${var}" in a for a in args[:2]):
                        rounds = [{**local, f"${var}": v} for v in values]
                        break
                for scope in rounds:
                    namespace, route = _value(args[0], scope), _value(args[1], scope)
                    if namespace is None or route is None:
                        unread.append(f"{rel}: register_rest_route({args[0][:40]}, {args[1][:40]})")
                        break
                    path_ = "/wp-json/" + "/".join(p.strip("/") for p in (namespace, route) if p.strip("/"))
                    path_ = re.sub(r"\(\?P<(\w+)>[^)]*\)", r":\1", path_)
                    key = ("REST", path_)
                    if key not in seen:
                        seen.add(key)
                        options = args[2] if len(args) > 2 else ""
                        out.append({"path": path_, "method": "REST", "file": rel, "framework": "WordPress REST",
                                    "methods": _rest_methods(options),
                                    **({"public": True} if _public(options) else {})})
                continue
            cap_at, slug_at, parent = MENU_FUNCS[func]
            if len(args) <= slug_at:
                continue
            slug = _value(args[slug_at], names)
            if not slug:
                continue
            capability = _value(args[cap_at], names) or ""
            screen = "admin.php"
            if parent == "parent":
                parent_slug = _value(args[0], names) or ""
                if parent_slug.endswith(".php") or ".php?" in parent_slug:
                    screen = parent_slug
            elif parent:
                screen = parent
            if slug.endswith(".php"):
                path_ = f"/wp-admin/{slug}"  # a submenu entry that links to a core screen
            else:
                joiner = "&" if "?" in screen else "?"
                path_ = f"/wp-admin/{screen}{joiner}page={slug}"
            key = ("PAGE", path_)
            if key not in seen:
                seen.add(key)
                out.append({"path": path_, "method": "PAGE", "file": rel, "framework": "WordPress admin",
                            "auth": True, "capability": capability, "slug": slug})
    out.sort(key=lambda r: (r["method"] != "PAGE", r["path"]))
    info["unread_rest_routes"] = unread[:20]  # calls whose namespace or route is computed: not guessed
    return out, shortcodes


# $ns = 'chatomatic/v1'; inside a function: the value a later call's $ns stands for.
LOCAL = re.compile(r"""\$(\w+)\s*=\s*([^;\n=][^;\n]{0,200});""")
FOREACH = re.compile(r"""foreach\s*\(\s*(?:array\s*\(|\[)(?P<items>[^\]\)]*)(?:\)|\])\s*as\s*(?:\$(?P<key>\w+)\s*=>\s*)?\$(?P<var>\w+)\s*\)""")


def _literal_loops(text: str) -> list[tuple[int, int, str, list[str]]]:
    """Each foreach over a literal list: (start, end of its body, the loop variable, its values). With
    ``$key => $value`` over a keyed list both names are given their own values."""
    loops = []
    for match in FOREACH.finditer(text):
        items = match.group("items")
        brace = text.find("{", match.end())
        if brace < 0 or brace - match.end() > 20:
            continue
        depth, end = 0, brace
        for end in range(brace, min(len(text), brace + 8000)):
            depth += {"{": 1, "}": -1}.get(text[end], 0)
            if depth == 0:
                break
        pairs = re.findall(r"""(['"])([^'"]*)\1\s*(?:=>\s*(['"])([^'"]*)\3)?""", items)
        if not pairs:
            continue
        if match.group("key"):
            loops.append((match.start(), end, match.group("key"), [p[1] for p in pairs]))
            loops.append((match.start(), end, match.group("var"), [p[3] or p[1] for p in pairs]))
        else:
            loops.append((match.start(), end, match.group("var"), [p[1] for p in pairs]))
    return loops


def _public(options: str) -> bool:
    """Does the route say anyone may call it (permission_callback __return_true, or a function returning true)?"""
    return bool(re.search(r"""['"]permission_callback['"]\s*=>\s*(?:['"]__return_true['"]|"""
                          r"""(?:static\s+)?function\s*\([^)]*\)\s*(?::\s*bool\s*)?\{\s*return\s+true\s*;\s*\}|"""
                          r"""fn\s*\([^)]*\)\s*=>\s*true\b)""", options))


def split_args(text: str, start: int, limit: int = 4000) -> list[str]:
    """The top-level arguments of a PHP call whose ``(`` ends just before ``start``, as source text."""
    args, depth, current, quote, i = [], 0, [], "", start
    end = min(len(text), start + limit)
    while i < end:
        char = text[i]
        if quote:
            current.append(char)
            if char == "\\" and i + 1 < end:
                current.append(text[i + 1])
                i += 2
                continue
            if char == quote:
                quote = ""
        elif char in "'\"":
            quote = char
            current.append(char)
        elif char in "([{":
            depth += 1
            current.append(char)
        elif char in ")]}":
            if depth == 0:
                if "".join(current).strip():
                    args.append("".join(current).strip())
                return args
            depth -= 1
            current.append(char)
        elif char == "," and depth == 0:
            args.append("".join(current).strip())
            current = []
        else:
            current.append(char)
        i += 1
    return args


def _value(arg: str, names: dict[str, str]) -> str | None:
    """A string argument's value: a literal, a translated literal (``__('x', 'domain')``), a constant or a
    property whose value the code sets once; ``None`` when it is computed."""
    arg = arg.strip()
    pieces = _concat(arg)
    if len(pieces) > 1:  # 'chatomatic' . '/v1', NS . '/cart', '/' . $route
        values = [_value(piece, names) for piece in pieces]
        return None if any(v is None for v in values) else "".join(values)  # type: ignore[arg-type]
    match = re.fullmatch(r"'((?:[^'\\]|\\.)*)'" + r'|"((?:[^"\\]|\\.)*)"', arg, re.S)
    if match:
        return match.group(1) if match.group(1) is not None else match.group(2)
    if re.fullmatch(r"\$\w+", arg) and arg in names:  # a local variable or a loop variable
        return names[arg]
    match = re.match(r"""(?:__|_x|esc_html__|esc_attr__|esc_html_x)\s*\(\s*(['"])(.*?)\1""", arg)
    if match:
        return match.group(2)
    match = re.fullmatch(r"(?:self::|static::|\w+::)?(\w+)", arg)
    if match and match.group(1) in names:
        return names[match.group(1)]
    match = re.fullmatch(r"\$this->(\w+)|self::\$(\w+)|static::\$(\w+)", arg)
    if match:
        return names.get("$" + next(g for g in match.groups() if g))
    return None


def _concat(arg: str) -> list[str]:
    """The parts of a PHP string concatenation (``a . b``), split only outside quotes and brackets."""
    parts, current, quote, depth = [], [], "", 0
    for char in arg:
        if quote:
            current.append(char)
            if char == quote and (len(current) < 2 or current[-2] != "\\"):
                quote = ""
            continue
        if char in "'\"":
            quote = char
        elif char in "([":
            depth += 1
        elif char in ")]":
            depth -= 1
        elif char == "." and depth == 0:
            parts.append("".join(current).strip())
            current = []
            continue
        current.append(char)
    parts.append("".join(current).strip())
    return [p for p in parts if p]


def _rest_methods(args: str) -> list[str]:
    found = re.findall(r"""['"]methods['"]\s*=>\s*(?:\\?WP_REST_Server::(\w+)|['"]([^'"]+)['"]|"""
                       r"""(?:array\s*\(|\[)([^\])]*)[\])])""", args)
    out = []
    for constant, literal, listed in found:
        if listed:  # array('POST', 'GET') or ['POST']
            value = ", ".join(v for _q, v in re.findall(r"""(['"])([^'"]+)\1""", listed))
        else:
            value = {"READABLE": "GET", "CREATABLE": "POST", "EDITABLE": "POST, PUT, PATCH", "DELETABLE": "DELETE",
                     "ALLMETHODS": "ANY"}.get(constant, constant) if constant else literal
        out += [m.strip().upper() for m in value.split(",") if m.strip()]
    return out or ["GET"]


def is_rest_call(path: str, namespaces: set[str]) -> bool:
    """A path a client-side ``apiFetch({path: ...})`` sends to the REST API, not a page."""
    clean = path.strip("/")
    return any(clean == ns or clean.startswith(ns + "/") for ns in namespaces) or bool(
        re.match(r"^(wp/v2|[\w-]+/v\d+)(/|$)", clean))
