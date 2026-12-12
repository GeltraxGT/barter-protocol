#!/usr/bin/env python3
"""Constrained-bandwidth benchmark for the Barter Protocol.

Deterministic, seeded simulation. Many synthetic requests with varied
resource sizes, hard budgets, latency caps, quality floors and link
bandwidths are served three ways:

  fixed-full  always serve the full representation
  fixed-lite  always serve the lite representation
  barter      negotiate per request via barter.core.negotiate

Success definition is IDENTICAL for every contender: the served
representation must fit the request's hard max_bytes, its estimated
latency must fit the hard max_latency_ms, and its quality must meet
the hard quality_floor. A contender that serves something outside
those bounds has failed that request, however good the content is.

Metrics per contender: success_rate, mean_quality (of successes),
mean_bytes (of successes), mean_bytes_all (over all requests, where a
barter no-deal serves 0 bytes), and mean_rounds (barter only; the
fixed contenders do not negotiate, so their rounds are 0).

Usage:
    python3 bench/benchmark.py [--seed N] [--requests N] [--out PATH]

Writes bench/results.json (next to this file by default) and prints a
table. The core (barter.core, Slice A) is imported lazily inside the
barter contender, so this module is importable before the core lands;
running the benchmark without the core fails with a clear message.

Honest limits: synthetic workload, toy utility model, estimated (not
measured) latency, localhost. See SPEC.md section 10.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import sys
from dataclasses import dataclass
from pathlib import Path

# Representation ladder, mirroring CONTRACT.md / SPEC.md section 3.
# The barter contender itself uses barter.core; the ladder here is only
# for scoring the fixed contenders under the same success definition.
LADDER = {
    "full": (1.00, 1.00),
    "lite": (0.65, 0.35),
    "text": (0.35, 0.08),
    "deferred": (0.15, 0.01),
}

DEFAULT_SEED = 20261212
DEFAULT_REQUESTS = 2000

SUCCESS_DEFINITION = (
    "served representation fits hard max_bytes AND estimated latency "
    "fits hard max_latency_ms AND quality >= hard quality_floor; "
    "identical for fixed-full, fixed-lite and barter"
)


@dataclass(frozen=True)
class SimRequest:
    """One synthetic request in the workload."""

    index: int
    full_bytes: int
    max_bytes: int
    max_latency_ms: float
    quality_floor: float
    bandwidth_kbps: float
    rtt_ms: float
    queue_ms: float


def bytes_for(full_bytes: int, representation: str) -> int:
    """Byte size of a representation: max(64, ceil(full_bytes * factor))."""
    _quality, factor = LADDER[representation]
    return max(64, math.ceil(full_bytes * factor))


def est_latency_ms(num_bytes: int, bandwidth_kbps: float,
                   rtt_ms: float, queue_ms: float) -> float:
    """rtt + queue + bytes*8/bandwidth_kbps (bits / kbps = ms)."""
    return rtt_ms + queue_ms + num_bytes * 8.0 / bandwidth_kbps


def is_success(num_bytes: int, latency_ms: float, quality: float,
               request: SimRequest) -> bool:
    """The one success definition shared by every contender."""
    return (
        num_bytes <= request.max_bytes
        and latency_ms <= request.max_latency_ms
        and quality >= request.quality_floor
    )


def generate_requests(seed: int = DEFAULT_SEED,
                      count: int = DEFAULT_REQUESTS) -> list[SimRequest]:
    """Deterministic workload: same seed -> same requests, always."""
    rng = random.Random(seed)
    requests: list[SimRequest] = []
    for i in range(count):
        # Resource sizes: log-uniform 20 KB .. 2 MB (articles to media).
        full_bytes = int(math.exp(rng.uniform(math.log(20_000),
                                              math.log(2_000_000))))
        # Constrained links dominate: 56 kbps .. 20 Mbps, weighted low.
        bandwidth_kbps = rng.choices(
            [56, 128, 256, 512, 1000, 2500, 5000, 20000],
            weights=[2, 4, 6, 8, 8, 5, 4, 2],
        )[0] * rng.uniform(0.8, 1.2)
        rtt_ms = rng.uniform(20.0, 160.0)
        queue_ms = rng.choice([0.0, 0.0, 25.0, 75.0, 200.0])
        # Hard byte budget: 2% .. 120% of the full size. Budgets below
        # 100% are where fixed-full fails and haggling has to earn it.
        max_bytes = max(64, int(full_bytes * rng.uniform(0.02, 1.20)))
        # Hard latency cap: 200 ms .. 8 s, log-uniform.
        max_latency_ms = math.exp(rng.uniform(math.log(200.0),
                                              math.log(8000.0)))
        quality_floor = rng.choices(
            [0.10, 0.30, 0.50, 0.60, 0.80, 0.95],
            weights=[3, 5, 5, 4, 3, 1],
        )[0]
        requests.append(SimRequest(
            index=i,
            full_bytes=full_bytes,
            max_bytes=max_bytes,
            max_latency_ms=max_latency_ms,
            quality_floor=quality_floor,
            bandwidth_kbps=bandwidth_kbps,
            rtt_ms=rtt_ms,
            queue_ms=queue_ms,
        ))
    return requests


def _summarise(outcomes: list[dict]) -> dict:
    """Aggregate per-request outcomes into contender metrics."""
    total = len(outcomes)
    successes = [o for o in outcomes if o["success"]]
    return {
        "requests": total,
        "successes": len(successes),
        "success_rate": round(len(successes) / total, 4) if total else 0.0,
        "mean_quality": (
            round(sum(o["quality"] for o in successes) / len(successes), 4)
            if successes else 0.0
        ),
        "mean_bytes": (
            round(sum(o["bytes"] for o in successes) / len(successes), 1)
            if successes else 0.0
        ),
        "mean_bytes_all": (
            round(sum(o["bytes"] for o in outcomes) / total, 1)
            if total else 0.0
        ),
        "mean_rounds": (
            round(sum(o["rounds"] for o in outcomes) / total, 3)
            if total else 0.0
        ),
    }


def run_fixed(requests: list[SimRequest], representation: str) -> dict:
    """Serve every request the same representation, no negotiation."""
    quality, _factor = LADDER[representation]
    outcomes = []
    for req in requests:
        num_bytes = bytes_for(req.full_bytes, representation)
        latency = est_latency_ms(num_bytes, req.bandwidth_kbps,
                                 req.rtt_ms, req.queue_ms)
        outcomes.append({
            "success": is_success(num_bytes, latency, quality, req),
            "quality": quality,
            "bytes": num_bytes,
            "rounds": 0,
        })
    return _summarise(outcomes)


def _load_core():
    """Import barter.core lazily; clear error if Slice A has not landed."""
    repo_root = Path(__file__).resolve().parent.parent
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    try:
        from barter import core
    except ImportError as exc:
        raise SystemExit(
            "bench/benchmark.py needs barter.core (Slice A) to run the "
            f"barter contender, and it is not importable yet: {exc}"
        ) from exc
    return core


def run_barter(requests: list[SimRequest], core=None) -> dict:
    """Negotiate every request via barter.core.negotiate.

    The opening ask is stricter than the hard limits (soft bytes 60%
    of hard, soft latency 70% of hard, soft quality floor 0.2 above
    hard, capped at 1.0) so concessions and rounds are exercised
    rather than every deal closing in round 1. Hard limits are the
    request's budgets, unchanged.
    """
    if core is None:
        core = _load_core()
    outcomes = []
    for req in requests:
        resource = core.Resource(
            id=f"resource-{req.index}",
            title=f"Synthetic resource {req.index}",
            full_bytes=req.full_bytes,
        )
        offer = core.Offer(
            resource_id=resource.id,
            max_bytes=req.max_bytes,
            max_latency_ms=req.max_latency_ms,
            quality_floor=req.quality_floor,
            soft_max_bytes=max(64, int(req.max_bytes * 0.6)),
            soft_max_latency_ms=req.max_latency_ms * 0.7,
            soft_quality_floor=min(1.0, req.quality_floor + 0.2),
            max_rounds=6,
        )
        policy = core.ServerPolicy(
            bandwidth_kbps=req.bandwidth_kbps,
            rtt_ms=req.rtt_ms,
            queue_ms=req.queue_ms,
        )
        result = core.negotiate(resource, offer, policy)
        rounds = getattr(result, "rounds", 0)
        representation = getattr(result, "representation", None)
        if representation is None:
            # NoDeal: nothing served. Counts as a failure under the
            # shared success definition (honest no-deal, 0 bytes).
            outcomes.append({"success": False, "quality": 0.0,
                             "bytes": 0, "rounds": rounds})
            continue
        num_bytes = result.bytes
        latency = result.est_latency_ms
        quality = result.quality
        outcomes.append({
            "success": is_success(num_bytes, latency, quality, req),
            "quality": quality,
            "bytes": num_bytes,
            "rounds": rounds,
        })
    return _summarise(outcomes)


def run_benchmark(seed: int = DEFAULT_SEED,
                  count: int = DEFAULT_REQUESTS, core=None) -> dict:
    """Run all three contenders over one seeded workload."""
    requests = generate_requests(seed=seed, count=count)
    return {
        "seed": seed,
        "requests": count,
        "success_definition": SUCCESS_DEFINITION,
        "workload": {
            "full_bytes": "log-uniform 20 KB .. 2 MB",
            "bandwidth_kbps": "56 kbps .. 20 Mbps, weighted toward constrained links",
            "max_bytes": "2% .. 120% of full size",
            "max_latency_ms": "log-uniform 200 ms .. 8 s",
            "quality_floor": "one of 0.10/0.30/0.50/0.60/0.80/0.95, weighted",
            "barter_soft_ask": "60% of hard bytes, 70% of hard latency, floor + 0.2",
        },
        "contenders": {
            "fixed-full": run_fixed(requests, "full"),
            "fixed-lite": run_fixed(requests, "lite"),
            "barter": run_barter(requests, core=core),
        },
    }


def format_table(results: dict) -> str:
    """Human-readable table of contender metrics."""
    header = (
        f"{'contender':<12} {'success':>9} {'mean qual':>10} "
        f"{'mean bytes':>12} {'bytes/all':>12} {'mean rounds':>12}"
    )
    lines = [
        f"Barter benchmark — seed {results['seed']}, "
        f"{results['requests']} requests",
        f"Success: {results['success_definition']}",
        "",
        header,
        "-" * len(header),
    ]
    for name, m in results["contenders"].items():
        lines.append(
            f"{name:<12} {m['success_rate']:>8.1%} "
            f"{m['mean_quality']:>10.3f} {m['mean_bytes']:>12,.0f} "
            f"{m['mean_bytes_all']:>12,.0f} {m['mean_rounds']:>12.2f}"
        )
    lines.append("")
    lines.append(
        "mean qual / mean bytes are over successes only; bytes/all is "
        "over every request (barter no-deal serves 0). Fixed contenders "
        "do not negotiate, so their rounds are 0."
    )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Barter Protocol constrained-bandwidth benchmark")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--requests", type=int, default=DEFAULT_REQUESTS)
    parser.add_argument(
        "--out", type=Path,
        default=Path(__file__).resolve().parent / "results.json",
        help="where to write results JSON (default: bench/results.json)")
    args = parser.parse_args(argv)
    if args.requests < 1:
        parser.error("--requests must be at least 1")

    results = run_benchmark(seed=args.seed, count=args.requests)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(results, indent=2) + "\n",
                        encoding="utf-8")
    print(format_table(results))
    print(f"\nWrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
