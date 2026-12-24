"""A client address per conversation (network.client_address in leanqa.yml).

Behind a private gateway every test conversation comes from one IP, so an app's per-IP rate limit (a chat widget's
"5 messages a minute") throttles the whole run. With ``client_address`` each scenario (or each ``each:`` row, or
the whole run) sends its own address in a header the gateway forwards (``X-Forwarded-For`` by default), drawn
from ``pool`` (a CIDR such as 10.77.0.0/16, or a list). It is sent only to the app's own origin, never to other
hosts, and only has an effect where the app trusts that header from the tester's gateway: it is meant for the
tester's own site.
"""

from __future__ import annotations

import hashlib
import ipaddress
from typing import Any
from urllib.parse import urlsplit


class AddressPool:
    """Addresses from a CIDR or a list, handed out in order from a start that depends on ``seed`` (the run id), so
    two runs do not start on the same address."""

    def __init__(self, pool: str | list[str], seed: str = ""):
        if isinstance(pool, list):
            self.items: list[str] | None = [str(ipaddress.ip_address(str(a).strip())) for a in pool]
            self.size = len(self.items)
        else:
            self.items = None
            self.network = ipaddress.ip_network(str(pool).strip(), strict=False)
            usable = self.network.num_addresses - (2 if self.network.num_addresses > 2 else 0)
            self.size = max(1, usable)
        if not self.size:
            raise ValueError("network.client_address.pool holds no address")
        self.offset = int(hashlib.sha256(seed.encode()).hexdigest(), 16) % self.size if seed else 0
        self.given: dict[str, str] = {}

    def at(self, index: int) -> str:
        index = (self.offset + index) % self.size
        if self.items is not None:
            return self.items[index]
        first = 1 if self.network.num_addresses > 2 else 0
        return str(self.network.network_address + first + index)

    def for_key(self, key: str) -> str:
        """The same address for the same key, a new one for each new key."""
        if key not in self.given:
            self.given[key] = self.at(len(self.given))
        return self.given[key]


def key_for(per: str, scenario_name: str, run_id: str) -> str:
    """Which conversations share an address: every scenario of the run, each scenario (its rows share), or each
    row of an ``each:`` table (each expanded scenario)."""
    if per == "run":
        return run_id
    if per == "scenario":
        return scenario_name.split(" [", 1)[0]  # rows of one each: table are named "<name> [k=v]"
    return scenario_name


def same_origin(url: str, base_url: str) -> bool:
    a, b = urlsplit(url), urlsplit(base_url)
    return (a.scheme, a.netloc.lower()) == (b.scheme, b.netloc.lower())


def choose(ctx: Any, scenario: Any) -> str:
    """The address for a scenario ("" when none): its own ``client_address:``, else one from the pool."""
    own = getattr(scenario, "client_address", None)
    if own is False:
        return ""
    if isinstance(own, str) and own:
        return own
    spec = ctx.spec.network.client_address if ctx.spec is not None else None
    if spec is None:
        return ""
    if ctx.client_pool is None:
        ctx.client_pool = AddressPool(spec.pool, ctx.run_id)
    return ctx.client_pool.for_key(key_for(spec.per, scenario.name, ctx.run_id))


def header_name(ctx: Any) -> str:
    spec = ctx.spec.network.client_address if ctx.spec is not None else None
    return spec.header if spec is not None else "X-Forwarded-For"


async def install(ctx: Any, context: Any) -> None:
    """Add the current address to every request the browser sends to the app's origin. Installed once per browser
    context; ``ctx.client_address`` says which address (none: the request goes unchanged)."""
    if getattr(context, "_leanqa_client_address", False):
        return
    name = header_name(ctx)

    async def add_header(route: Any, request: Any) -> None:
        address = ctx.client_address
        if address and same_origin(request.url, ctx.base_url):
            await route.fallback(headers={**request.headers, name.lower(): address})
        else:
            await route.fallback()

    await context.route("**/*", add_header)
    context._leanqa_client_address = True
    ctx.log(f"client address: the browser sends {name} to {urlsplit(ctx.base_url).netloc} only")


THROTTLE_FIELDS = ("throttled_until", "throttle_wait_s", "throttle_url", "extra_delay_ms", "calm_pages")


def switch(ctx: Any, address: str) -> None:
    """Keep the rate-limit back-off per address: what one throttled conversation learnt does not slow the next.
    The state without an address is kept under ""."""
    previous = ctx.client_address
    if previous == address:
        return
    ctx.client_throttle[previous] = {f: getattr(ctx, f) for f in THROTTLE_FIELDS}
    saved = ctx.client_throttle.get(address, {})
    for f in THROTTLE_FIELDS:
        setattr(ctx, f, saved.get(f, "" if f == "throttle_url" else 0))
    ctx.client_address = address
