"""A stand-in for wp-cli on a shared WordPress site, for tests/test_round15.py.

`fake_wp.py DB eval-file - [--user=NAME]` reads LeanQA's PHP from stdin, recognises which recipe it is (site lock,
state snapshot, restore, auth cookie) and acts on DB, a JSON file holding options, tables and the lock.
`fake_wp.py DB plugin-write TABLE OPTION` is what a third-party plugin does on the server during a run: it adds a
row and changes an option, which no browser request shows.
"""

import base64
import json
import re
import sys
import time
from fnmatch import fnmatch

db_path, *args = sys.argv[1:]


def load():
    with open(db_path) as handle:
        return json.load(handle)


def save(db):
    with open(db_path, "w") as handle:
        json.dump(db, handle)


def b64(php, index):
    return json.loads(base64.b64decode(re.findall(r'base64_decode\("([^"]+)"\)', php)[index]))


db = load()
if args[:1] == ["plugin-write"]:
    table, option = args[1], args[2]
    rows = db["tables"][table]["rows"]
    rows.append((max(rows) if rows else 0) + 1)
    db["options"][option] = "changed by the plugin"
    save(db)
    print("ok")
    sys.exit(0)

assert args[:2] == ["eval-file", "-"], args
php = sys.stdin.read()
if "leanqa_lock" in php and "add_option" in php:
    want = b64(php, 0)
    now = time.time()
    current = db.get("lock")
    if "if (true)" in php:  # release
        if current and current["run"] == want["run"]:
            db["lock"] = None
            save(db)
        print(json.dumps({"released": True}))
    elif current and current["run"] != want["run"] and current["expires"] > now:
        print(json.dumps({"held": current}))
    else:
        db["lock"] = {"run": want["run"], "holder": want["holder"], "started": now, "expires": now + want["ttl"]}
        save(db)
        print(json.dumps({"ok": True}))
elif "SHOW TABLES" in php:
    likes, only = b64(php, 0), b64(php, 1)
    globs = [like.replace("\\_", "_").replace("%", "*") for like in likes]
    options = {k: v for k, v in db["options"].items() if any(fnmatch(k, g) for g in globs)}
    tables = {}
    for name, table in db["tables"].items():
        if only and name not in only and name.removeprefix("wp_") not in only:
            continue
        tables[name] = {"rows": len(table["rows"]), "key": "id", "max_id": max(table["rows"]) if table["rows"] else None}
    print(json.dumps({"options": options, "tables": tables, "prefix": "wp_"}))
elif "wp_cache_flush" in php:
    options, rows = b64(php, 0), b64(php, 1)
    for name, value in options.items():
        if value is None:
            db["options"].pop(name, None)
        else:
            db["options"][name] = value
    deleted = {}
    for table, (_key, top) in rows.items():
        before = db["tables"][table]["rows"]
        db["tables"][table]["rows"] = [r for r in before if r <= top]
        deleted[table] = len(before) - len(db["tables"][table]["rows"])
    save(db)
    print(json.dumps({"options": len(options), "rows": deleted}))
else:
    sys.stderr.write("fake wp: unknown recipe\n")
    sys.exit(2)
