# Security policy

## Why this matters for LeanQA

LeanQA is a local tool with real powers on the machine it runs on. It can:

- start your application with a shell command (after you allowed it),
- drive a browser that submits data into the sites it tests (after you allowed it),
- read the project folders you point it at,
- store API keys for model providers.

Its HTTP server therefore follows a local-only design:

- It listens on `127.0.0.1` by default. Docker publishes it as `127.0.0.1:7878` only.
- It checks the `Host` header of every request and refuses names that are not local
  (`localhost`, `127.0.0.1`, `::1`, `[::1]`, `host.docker.internal`, `0.0.0.0`, and the address set in
  `LEANQA_HOST`) unless they are listed in `LEANQA_ALLOWED_HOSTS`. This blocks DNS-rebinding attacks.
- It refuses state-changing requests (anything but GET/HEAD/OPTIONS) whose `Origin` is another website,
  so a page you visit cannot make LeanQA start processes. WebSockets are checked the same way, on every
  connection, and the data folder is private to its owner (mode 0700, and 0600 for the database).
- Starting the app and submitting forms require permission, given in the panel, with `--yes`, or by an
  agent that was told the user agreed.
- API keys are masked in every API response.

There is **no authentication** on the panel or the API. Do not expose the port to a network you do not
fully trust (do not set `LEANQA_HOST=0.0.0.0` outside a container, do not publish the Docker port on
all interfaces, do not set `LEANQA_ALLOWED_HOSTS=*` on a shared machine).

## Supported versions

LeanQA is young; security fixes go into the latest release only.

## Reporting a vulnerability

Please report vulnerabilities privately, not in public issues:

- use GitHub's private vulnerability reporting on <https://github.com/faridmasoum/leanqa> (*Security* tab >
  *Report a vulnerability*).

Include what you found, how to reproduce it, and the impact you see. Reports are acknowledged as soon as
possible, and reporters are credited in the release notes unless they prefer otherwise.

Especially interesting: ways for a website (including a site under test) to make LeanQA run commands,
read files or change its configuration; bypasses of the Host / Origin checks; ways to read stored API
keys through the API; and ways for the companion extension to leak data.
