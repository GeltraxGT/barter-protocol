"""Barter Protocol negotiation core.

Every request negotiates.  The client offers a budget (maximum bytes,
maximum latency, and a quality floor); the server counter-offers one of a
fixed ladder of representations; an agreement is struck per request, or the
parties reach an honest no-deal.

The module is deterministic and uses only the Python standard library.
See ``CONTRACT.md`` for the binding build contract this implements.

Utility functions
-----------------
``client_utility(counter, offer)`` is in ``[0, 1]``::

    0.70 * quality
    + 0.18 * clamp(1 - bytes / hard_max_bytes, -1, 1)
    + 0.12 * clamp(1 - est_latency_ms / hard_max_latency_ms, -1, 1)

clamped to ``[0, 1]``.  Quality dominates, so a client prefers the full
representation when it fits comfortably, while byte and latency savings
still matter.  Ratios are measured against the *hard* budgets, so utility
is comparable across concession rounds.

``server_utility(counter, policy)`` is in ``[0, 1]``::

    clamp(quality_value * quality
          * exp(-byte_cost * scarcity * bytes / 2_000_000), 0, 1)

where ``scarcity = clamp(1000 / bandwidth_kbps, 0.25, 4.0)``.  The server
is rewarded for quality delivered and penalised (exponentially, hence
smoothly and never below zero) for bytes served; scarce bandwidth raises
the effective byte cost, so under load the server would rather sell
``lite`` than ``full``.  At the default policy a 100 kB full
representation scores about 0.95 and a 1 MB one about 0.61 (``lite``
about 0.55), so size alone only tips the server toward degradation for
genuinely large resources.

The server counters with the feasible variant maximising the Nash product
``client_utility * server_utility`` (ties: higher quality, then fewer
bytes).  ``fairness`` is the Jain-style balance
``1 - abs(cu - su) / max(cu + su, eps)``, in ``[0, 1]``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional, Union

__all__ = [
    "REPRESENTATIONS",
    "Resource",
    "Offer",
    "Counter",
    "Agreement",
    "NoDeal",
    "ServerPolicy",
    "bytes_for",
    "estimate_latency_ms",
    "est_latency_ms",
    "variants",
    "client_utility",
    "server_utility",
    "fairness",
    "negotiate",
]

#: Fixed representation ladder: name -> (quality, byte factor of full_bytes).
#: Ordered best quality first.
REPRESENTATIONS: dict[str, dict[str, float]] = {
    "full": {"quality": 1.00, "byte_factor": 1.00},
    "lite": {"quality": 0.65, "byte_factor": 0.35},
    "text": {"quality": 0.35, "byte_factor": 0.08},
    "deferred": {"quality": 0.15, "byte_factor": 0.01},
}

_MIN_BYTES = 64
_EPS = 1e-9


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _get(obj: Any, name: str, default: Any = None) -> Any:
    """Read ``name`` from a dataclass-like object or a mapping."""
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------


@dataclass
class Resource:
    """A negotiable resource. ``full_bytes`` is the size of ``full``."""

    id: str
    title: str
    full_bytes: int

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id:
            raise ValueError("Resource.id must be a non-empty string")
        if int(self.full_bytes) != self.full_bytes or self.full_bytes <= 0:
            raise ValueError("Resource.full_bytes must be a positive integer")
        self.full_bytes = int(self.full_bytes)

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "title": self.title, "full_bytes": self.full_bytes}


@dataclass
class Offer:
    """The client's budget for one request.

    ``max_bytes`` / ``max_latency_ms`` / ``quality_floor`` are the *hard*
    limits: an agreement never exceeds them.  The ``soft_*`` values are the
    opening ask and default to the hard values; concessions move from soft
    toward (never past) hard.  A soft value looser than its hard limit is
    clamped to the hard limit, so the opening ask can never authorise
    breaking the budget.
    """

    resource_id: str
    max_bytes: int
    max_latency_ms: float
    quality_floor: float
    soft_max_bytes: Optional[int] = None
    soft_max_latency_ms: Optional[float] = None
    soft_quality_floor: Optional[float] = None
    max_rounds: int = 6

    def __post_init__(self) -> None:
        if self.max_bytes < 0:
            raise ValueError("Offer.max_bytes must be >= 0")
        if self.max_latency_ms < 0:
            raise ValueError("Offer.max_latency_ms must be >= 0")
        if int(self.max_rounds) != self.max_rounds or self.max_rounds < 1:
            raise ValueError("Offer.max_rounds must be a positive integer")
        self.max_bytes = int(self.max_bytes)
        self.max_latency_ms = float(self.max_latency_ms)
        self.quality_floor = float(self.quality_floor)
        self.max_rounds = int(self.max_rounds)

        if self.soft_max_bytes is None:
            self.soft_max_bytes = self.max_bytes
        if self.soft_max_latency_ms is None:
            self.soft_max_latency_ms = self.max_latency_ms
        if self.soft_quality_floor is None:
            self.soft_quality_floor = self.quality_floor
        # Soft limits must be at least as strict as hard limits.
        self.soft_max_bytes = int(min(self.soft_max_bytes, self.max_bytes))
        self.soft_max_latency_ms = float(
            min(self.soft_max_latency_ms, self.max_latency_ms)
        )
        self.soft_quality_floor = float(
            max(self.soft_quality_floor, self.quality_floor)
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "resource_id": self.resource_id,
            "max_bytes": self.max_bytes,
            "max_latency_ms": self.max_latency_ms,
            "quality_floor": self.quality_floor,
            "soft_max_bytes": self.soft_max_bytes,
            "soft_max_latency_ms": self.soft_max_latency_ms,
            "soft_quality_floor": self.soft_quality_floor,
            "max_rounds": self.max_rounds,
        }


@dataclass
class ServerPolicy:
    """Server-side conditions and preferences.

    Load is expressed by raising ``queue_ms`` and/or lowering
    ``bandwidth_kbps``; both feed the latency estimate, and scarce
    bandwidth also raises the server's effective byte cost.
    """

    bandwidth_kbps: float = 1000.0
    rtt_ms: float = 20.0
    queue_ms: float = 0.0
    byte_cost: float = 1.0
    quality_value: float = 1.0

    def __post_init__(self) -> None:
        if self.bandwidth_kbps <= 0:
            raise ValueError("ServerPolicy.bandwidth_kbps must be > 0")
        if self.rtt_ms < 0 or self.queue_ms < 0:
            raise ValueError("ServerPolicy.rtt_ms and queue_ms must be >= 0")
        if self.byte_cost < 0 or self.quality_value < 0:
            raise ValueError(
                "ServerPolicy.byte_cost and quality_value must be >= 0"
            )
        self.bandwidth_kbps = float(self.bandwidth_kbps)
        self.rtt_ms = float(self.rtt_ms)
        self.queue_ms = float(self.queue_ms)
        self.byte_cost = float(self.byte_cost)
        self.quality_value = float(self.quality_value)

    def to_dict(self) -> dict[str, Any]:
        return {
            "bandwidth_kbps": self.bandwidth_kbps,
            "rtt_ms": self.rtt_ms,
            "queue_ms": self.queue_ms,
            "byte_cost": self.byte_cost,
            "quality_value": self.quality_value,
        }


@dataclass
class Counter:
    """A server counter-offer: one representation, priced in utility."""

    representation: str
    bytes: int
    est_latency_ms: float
    quality: float
    client_utility: float
    server_utility: float
    round: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "representation": self.representation,
            "bytes": self.bytes,
            "est_latency_ms": self.est_latency_ms,
            "quality": self.quality,
            "client_utility": self.client_utility,
            "server_utility": self.server_utility,
            "round": self.round,
        }


@dataclass
class Agreement:
    """A struck deal.  Always within the offer's hard limits."""

    resource_id: str
    representation: str
    bytes: int
    est_latency_ms: float
    quality: float
    rounds: int
    transcript: list[dict[str, Any]] = field(default_factory=list)
    client_utility: float = 0.0
    server_utility: float = 0.0
    fairness: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "resource_id": self.resource_id,
            "representation": self.representation,
            "bytes": self.bytes,
            "est_latency_ms": self.est_latency_ms,
            "quality": self.quality,
            "rounds": self.rounds,
            "transcript": [dict(event) for event in self.transcript],
            "client_utility": self.client_utility,
            "server_utility": self.server_utility,
            "fairness": self.fairness,
        }


@dataclass
class NoDeal:
    """An honest failure to agree, with the closest variant named."""

    resource_id: str
    reason: str
    rounds: int
    transcript: list[dict[str, Any]] = field(default_factory=list)
    closest: Optional[Counter] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "resource_id": self.resource_id,
            "reason": self.reason,
            "rounds": self.rounds,
            "transcript": [dict(event) for event in self.transcript],
            "closest": self.closest.to_dict() if self.closest else None,
        }


# ---------------------------------------------------------------------------
# Ladder helpers
# ---------------------------------------------------------------------------


def bytes_for(resource: Union[Resource, int], representation: str) -> int:
    """Bytes of ``representation``: ``max(64, ceil(full_bytes * factor))``.

    ``resource`` may be a :class:`Resource` or a bare ``full_bytes`` int.
    """
    try:
        factor = REPRESENTATIONS[representation]["byte_factor"]
    except KeyError:
        raise ValueError(f"unknown representation: {representation!r}") from None
    full_bytes = resource if isinstance(resource, int) else resource.full_bytes
    return max(_MIN_BYTES, math.ceil(full_bytes * factor))


def estimate_latency_ms(
    byte_count: int, policy: Optional[ServerPolicy] = None
) -> float:
    """Estimated latency: ``rtt_ms + queue_ms + bytes*8 / bandwidth_kbps``.

    ``bytes * 8`` is bits and kbps is bits per millisecond, so the quotient
    is milliseconds.  Rounded to 3 decimals so the value reported in an
    agreement is exactly the value feasibility was checked against.
    """
    policy = policy or ServerPolicy()
    latency = (
        policy.rtt_ms
        + policy.queue_ms
        + byte_count * 8 / policy.bandwidth_kbps
    )
    return round(latency, 3)


#: Alias matching the contract's name for the latency estimate.
est_latency_ms = estimate_latency_ms


def variants(
    resource: Resource, policy: Optional[ServerPolicy] = None
) -> list[dict[str, Any]]:
    """The representation ladder for ``resource``, best quality first.

    Each entry is a Counter-ready dict with ``representation`` (also under
    ``name``), ``quality``, ``byte_factor``, ``bytes`` and
    ``est_latency_ms`` under ``policy`` (default policy if omitted).
    """
    policy = policy or ServerPolicy()
    result = []
    for name, spec in REPRESENTATIONS.items():
        byte_count = bytes_for(resource, name)
        result.append(
            {
                "representation": name,
                "name": name,
                "quality": spec["quality"],
                "byte_factor": spec["byte_factor"],
                "bytes": byte_count,
                "est_latency_ms": estimate_latency_ms(byte_count, policy),
            }
        )
    return result


# ---------------------------------------------------------------------------
# Utilities
# ---------------------------------------------------------------------------


def client_utility(counter: Union[Counter, Mapping[str, Any]], offer: Offer) -> float:
    """Client utility in ``[0, 1]``; see module docstring for the formula.

    Accepts a :class:`Counter` or a variant dict.  Bytes/latency are scored
    against the offer's hard budgets; a zero budget scores any positive
    cost at the worst term (-1) rather than dividing by zero.
    """
    quality = float(_get(counter, "quality", 0.0))
    byte_count = float(_get(counter, "bytes", 0))
    latency = float(_get(counter, "est_latency_ms", 0.0))
    hard_bytes = float(_get(offer, "max_bytes", 0))
    hard_latency = float(_get(offer, "max_latency_ms", 0.0))

    byte_ratio = byte_count / hard_bytes if hard_bytes > 0 else float("inf")
    latency_ratio = latency / hard_latency if hard_latency > 0 else float("inf")
    utility = (
        0.70 * quality
        + 0.18 * _clamp(1.0 - byte_ratio, -1.0, 1.0)
        + 0.12 * _clamp(1.0 - latency_ratio, -1.0, 1.0)
    )
    return round(_clamp(utility, 0.0, 1.0), 6)


def server_utility(
    counter: Union[Counter, Mapping[str, Any]],
    policy: Optional[ServerPolicy] = None,
) -> float:
    """Server utility in ``[0, 1]``; see module docstring for the formula."""
    policy = policy or ServerPolicy()
    quality = float(_get(counter, "quality", 0.0))
    byte_count = float(_get(counter, "bytes", 0))
    scarcity = _clamp(1000.0 / policy.bandwidth_kbps, 0.25, 4.0)
    utility = policy.quality_value * quality * math.exp(
        -policy.byte_cost * scarcity * byte_count / 2_000_000.0
    )
    return round(_clamp(utility, 0.0, 1.0), 6)


def fairness(client_u: float, server_u: float) -> float:
    """Jain-style balance of the two utilities, in ``[0, 1]``."""
    return round(
        _clamp(1.0 - abs(client_u - server_u) / max(client_u + server_u, _EPS),
               0.0, 1.0),
        6,
    )


# ---------------------------------------------------------------------------
# Negotiation
# ---------------------------------------------------------------------------


def _is_feasible(variant: Mapping[str, Any], limits: Mapping[str, float]) -> bool:
    return (
        variant["bytes"] <= limits["max_bytes"]
        and variant["est_latency_ms"] <= limits["max_latency_ms"]
        and variant["quality"] >= limits["quality_floor"]
    )


def _violations(
    variant: Mapping[str, Any], limits: Mapping[str, float]
) -> list[str]:
    """Human-readable hard-limit violations of ``variant``, naming fields."""
    problems = []
    if variant["bytes"] > limits["max_bytes"]:
        problems.append(
            f"max_bytes (needs {variant['bytes']} bytes"
            f" > max_bytes {int(limits['max_bytes'])})"
        )
    if variant["est_latency_ms"] > limits["max_latency_ms"]:
        problems.append(
            f"max_latency_ms (est_latency_ms {variant['est_latency_ms']}"
            f" > max_latency_ms {limits['max_latency_ms']})"
        )
    if variant["quality"] < limits["quality_floor"]:
        problems.append(
            f"quality_floor (quality {variant['quality']:.2f}"
            f" < quality_floor {limits['quality_floor']})"
        )
    return problems


def _make_counter(
    variant: Mapping[str, Any],
    offer: Offer,
    policy: ServerPolicy,
    round_number: int,
) -> Counter:
    return Counter(
        representation=variant["representation"],
        bytes=variant["bytes"],
        est_latency_ms=variant["est_latency_ms"],
        quality=variant["quality"],
        client_utility=client_utility(variant, offer),
        server_utility=server_utility(variant, policy),
        round=round_number,
    )


def _best_feasible(
    ladder: list[dict[str, Any]],
    limits: Mapping[str, float],
    offer: Offer,
    policy: ServerPolicy,
    round_number: int,
) -> Optional[Counter]:
    """Feasible variant maximising the Nash product.

    Ties break toward higher quality, then fewer bytes (contract rule 2).
    """
    feasible = [v for v in ladder if _is_feasible(v, limits)]
    if not feasible:
        return None
    counters = [_make_counter(v, offer, policy, round_number) for v in feasible]
    return max(
        counters,
        key=lambda c: (
            round(c.client_utility * c.server_utility, 12),
            c.quality,
            -c.bytes,
        ),
    )


def _closest(
    ladder: list[dict[str, Any]],
    hard: Mapping[str, float],
    offer: Offer,
    policy: ServerPolicy,
    round_number: int,
) -> Counter:
    """Variant nearest feasible: fewest violated constraints, then quality."""
    ranked = sorted(
        ladder,
        key=lambda v: (len(_violations(v, hard)), -v["quality"], v["bytes"]),
    )
    return _make_counter(ranked[0], offer, policy, round_number)


def negotiate(
    resource: Resource,
    offer: Offer,
    policy: Optional[ServerPolicy] = None,
) -> Union[Agreement, NoDeal]:
    """Negotiate one request.  Returns :class:`Agreement` or :class:`NoDeal`.

    Round 1 the client offers its soft budget; the server counters with
    the feasible variant maximising the Nash product and the client
    accepts.  If nothing is feasible at the current limits but the hard
    limits have not been reached, the client concedes one dimension at a
    time -- bytes, then latency, then quality floor, cycling -- each step
    halfway to the hard limit (bytes rounded up, latency to 3 decimals,
    quality floor to 4 decimals; a remaining gap too small to halve
    sensibly snaps to hard).  On the final available round the client
    concedes whatever remains to the hard limits, so a deal that is
    feasible at hard limits is never lost to asymptotic halfway steps
    when ``max_rounds >= 2``.  Concessions never pass the hard limits, and
    feasibility is only ever checked against limits at or inside them, so
    an agreement can never break the hard budget.

    If nothing is feasible even at hard limits the result is a
    :class:`NoDeal` naming the binding constraint(s) with the closest
    variant attached.  The one exception is ``max_rounds == 1`` with a
    soft budget that fits nothing: there is no round left to concede in,
    and the reason says so.  Deterministic: same inputs, same transcript.
    """
    policy = policy or ServerPolicy()
    if offer.resource_id != resource.id:
        raise ValueError(
            f"offer is for resource {offer.resource_id!r},"
            f" not {resource.id!r}"
        )

    ladder = variants(resource, policy)
    hard = {
        "max_bytes": float(offer.max_bytes),
        "max_latency_ms": float(offer.max_latency_ms),
        "quality_floor": float(offer.quality_floor),
    }
    current = {
        "max_bytes": float(offer.soft_max_bytes),
        "max_latency_ms": float(offer.soft_max_latency_ms),
        "quality_floor": float(offer.soft_quality_floor),
    }
    # Concession order (contract rule 3): bytes, latency, quality floor.
    dimensions = ["max_bytes", "max_latency_ms", "quality_floor"]
    next_dimension = 0

    transcript: list[dict[str, Any]] = []

    for round_number in range(1, offer.max_rounds + 1):
        asking_for = next(
            (v["representation"] for v in ladder if _is_feasible(v, current)),
            None,
        )
        transcript.append(
            {
                "round": round_number,
                "actor": "client",
                "type": "offer",
                "resource_id": resource.id,
                "max_bytes": int(current["max_bytes"]),
                "max_latency_ms": current["max_latency_ms"],
                "quality_floor": current["quality_floor"],
                "asking_for": asking_for,
            }
        )

        counter = _best_feasible(ladder, current, offer, policy, round_number)
        if counter is not None:
            # Current limits are always within hard limits (soft limits
            # are clamped to hard and concessions never pass hard), so a
            # counter feasible now is feasible against the hard budget.
            fair = fairness(counter.client_utility, counter.server_utility)
            transcript.append(
                {
                    "round": round_number,
                    "actor": "server",
                    "type": "counter",
                    "representation": counter.representation,
                    "bytes": counter.bytes,
                    "est_latency_ms": counter.est_latency_ms,
                    "quality": counter.quality,
                    "client_utility": counter.client_utility,
                    "server_utility": counter.server_utility,
                    "nash_product": round(
                        counter.client_utility * counter.server_utility, 6
                    ),
                }
            )
            transcript.append(
                {
                    "round": round_number,
                    "actor": "client",
                    "type": "accept",
                    "representation": counter.representation,
                    "bytes": counter.bytes,
                    "est_latency_ms": counter.est_latency_ms,
                    "quality": counter.quality,
                    "client_utility": counter.client_utility,
                    "server_utility": counter.server_utility,
                    "fairness": fair,
                }
            )
            return Agreement(
                resource_id=resource.id,
                representation=counter.representation,
                bytes=counter.bytes,
                est_latency_ms=counter.est_latency_ms,
                quality=counter.quality,
                rounds=round_number,
                transcript=transcript,
                client_utility=counter.client_utility,
                server_utility=counter.server_utility,
                fairness=fair,
            )

        at_hard = all(current[d] == hard[d] for d in dimensions)
        if at_hard or round_number == offer.max_rounds:
            closest = _closest(ladder, hard, offer, policy, round_number)
            closest_variant = next(
                v for v in ladder if v["representation"] == closest.representation
            )
            problems = _violations(closest_variant, hard)
            if problems:
                reason = (
                    "no representation fits the hard limits"
                    f" (max_bytes {offer.max_bytes},"
                    f" max_latency_ms {offer.max_latency_ms},"
                    f" quality_floor {offer.quality_floor}): closest is"
                    f" '{closest.representation}'"
                    f" (quality {closest.quality:.2f},"
                    f" {closest.bytes} bytes,"
                    f" est_latency_ms {closest.est_latency_ms}),"
                    f" which violates {'; '.join(problems)}"
                )
            else:
                # Feasible at hard limits but unreachable: only possible
                # when max_rounds left no room to concede from soft.
                reason = (
                    f"max_rounds ({offer.max_rounds}) exhausted before the"
                    " client could concede from its soft budget to the hard"
                    f" limits (max_bytes {offer.max_bytes},"
                    f" max_latency_ms {offer.max_latency_ms},"
                    f" quality_floor {offer.quality_floor}); closest"
                    f" '{closest.representation}' would fit the hard limits"
                )
            transcript.append(
                {
                    "round": round_number,
                    "actor": "server",
                    "type": "no_deal",
                    "resource_id": resource.id,
                    "reason": reason,
                    "closest": closest.to_dict(),
                    "max_bytes": offer.max_bytes,
                    "max_latency_ms": offer.max_latency_ms,
                    "quality_floor": offer.quality_floor,
                }
            )
            return NoDeal(
                resource_id=resource.id,
                reason=reason,
                rounds=round_number,
                transcript=transcript,
                closest=closest,
            )

        # Concede one dimension halfway to hard (skipping dimensions
        # already at hard), or everything remaining on the last chance.
        final_chance = round_number == offer.max_rounds - 1
        if final_chance:
            moved = [d for d in dimensions if current[d] != hard[d]]
            before = dict(current)
            current = dict(hard)
            transcript.append(
                {
                    "round": round_number,
                    "actor": "client",
                    "type": "concede",
                    "dimension": "+".join(moved),
                    "from": {d: before[d] for d in moved},
                    "to": {d: current[d] for d in moved},
                    "max_bytes": int(current["max_bytes"]),
                    "max_latency_ms": current["max_latency_ms"],
                    "quality_floor": current["quality_floor"],
                    "final": True,
                }
            )
            continue

        for _ in dimensions:
            dimension = dimensions[next_dimension % len(dimensions)]
            next_dimension += 1
            if current[dimension] != hard[dimension]:
                break
        before_value = current[dimension]
        halfway = (before_value + hard[dimension]) / 2.0
        if dimension == "max_bytes":
            # Integer bytes, rounded up toward hard; snap tiny gaps.
            new_value = float(math.ceil(halfway))
            if hard[dimension] - new_value <= 1:
                new_value = hard[dimension]
        elif dimension == "max_latency_ms":
            new_value = round(halfway, 3)
            if hard[dimension] - new_value <= 0.001:
                new_value = hard[dimension]
        else:  # quality_floor moves down toward hard
            new_value = round(halfway, 4)
            if new_value - hard[dimension] <= 0.0001:
                new_value = hard[dimension]
        # Never concede past hard, whatever the rounding did.
        if dimension == "quality_floor":
            new_value = max(new_value, hard[dimension])
        else:
            new_value = min(new_value, hard[dimension])
        current[dimension] = new_value
        transcript.append(
            {
                "round": round_number,
                "actor": "client",
                "type": "concede",
                "dimension": dimension,
                "from": before_value,
                "to": new_value,
                "max_bytes": int(current["max_bytes"]),
                "max_latency_ms": current["max_latency_ms"],
                "quality_floor": current["quality_floor"],
                "final": False,
            }
        )

    raise AssertionError("unreachable: loop always returns")  # pragma: no cover
