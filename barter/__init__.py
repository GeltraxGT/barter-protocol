"""Barter Protocol: every request negotiates.

The client offers a budget (max bytes, max latency, quality floor); the
server counter-offers a representation (full / lite / text / deferred);
an agreement is struck per request -- or an honest no-deal.
"""

from .core import (
    REPRESENTATIONS,
    Agreement,
    Counter,
    NoDeal,
    Offer,
    Resource,
    ServerPolicy,
    bytes_for,
    client_utility,
    est_latency_ms,
    estimate_latency_ms,
    fairness,
    negotiate,
    server_utility,
    variants,
)

__all__ = [
    "REPRESENTATIONS",
    "Agreement",
    "Counter",
    "NoDeal",
    "Offer",
    "Resource",
    "ServerPolicy",
    "bytes_for",
    "client_utility",
    "est_latency_ms",
    "estimate_latency_ms",
    "fairness",
    "negotiate",
    "server_utility",
    "variants",
]
