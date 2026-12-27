"""How loaded the machine running the browser is.

A page timing (LCP, layout shift, server response, a slow API call) measured while the CPUs are overcommitted says
more about the machine than about the app: a run on a host at load average 55 filed a layout shift that measured
0.000 on two reloads. The timing checks read this to say so (the finding becomes info) and every run result carries
the picture (``summary.host``).
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .context import RunContext

BUSY_PER_CPU = 1.5  # load average per CPU above which the machine is too busy for timings to mean much


def sample() -> dict[str, Any] | None:
    """The 1-minute load average now: ``{"load1", "cpus", "per_cpu", "busy"}``. None where the system does not give
    one (Windows has no ``os.getloadavg``)."""
    try:
        load1 = float(os.getloadavg()[0])
    except (AttributeError, OSError):
        return None
    cpus = os.cpu_count() or 1
    per_cpu = load1 / cpus
    return {"load1": round(load1, 2), "cpus": cpus, "per_cpu": round(per_cpu, 2), "busy": per_cpu > BUSY_PER_CPU}


def note(ctx: RunContext) -> dict[str, Any] | None:
    """Take a sample and keep the run's picture on the context: the load at the start, the highest and the latest,
    and whether any sample was busy. Returns the sample (None when the system gives none)."""
    # Looked up at call time (not imported by name) so a test can replace sample().
    now = sample()
    if now is None:
        return None
    seen = ctx.host_load
    if not seen:
        seen.update({"load_start": now["load1"], "load_max": now["load1"], "load_end": now["load1"],
                     "cpus": now["cpus"], "busy": now["busy"]})
    else:
        seen["load_max"] = max(seen["load_max"], now["load1"])
        seen["load_end"] = now["load1"]
        seen["busy"] = seen["busy"] or now["busy"]
    return now


def busy_sentence(now: dict[str, Any]) -> str:
    return (f" Measured while this machine was busy (load {now['load1']:g} on {now['cpus']} CPUs), so the number "
            "says little about the app; measure again on an idle machine.")


def busy_notice(ctx: RunContext) -> None:
    """The one notice of a run that timings were taken on a busy machine."""
    ctx.notice("busy-host", "Timings were measured on a busy machine",
               "Page and API timings measured while this machine was busy are reported as info only: the load, "
               "not the app, may be what made them slow.", level="info")
