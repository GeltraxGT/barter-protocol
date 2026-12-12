"""Client for the Barter Protocol HTTP layer (Slice B).  Stdlib urllib only."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request


class BarterError(Exception):
    """Unexpected HTTP failure talking to a Barter server."""

    def __init__(self, status: int, body: str):
        super().__init__(f"barter server returned {status}: {body}")
        self.status = status
        self.body = body


class BarterNoDeal(Exception):
    """Raised when negotiation ends in an honest no-deal (HTTP 409).

    Carries the server's NoDeal dict on ``.no_deal``.
    """

    def __init__(self, no_deal: dict):
        reason = no_deal.get("reason", "no deal") if isinstance(no_deal, dict) else "no deal"
        super().__init__(f"barter no-deal: {reason}")
        self.no_deal = no_deal


def fetch(base_url, resource_id, max_bytes, max_latency_ms, quality_floor, **kw):
    """Negotiate for ``resource_id`` within budget, then fetch the agreed
    representation.

    Extra keyword arguments are forwarded into the Offer JSON (e.g.
    ``soft_max_bytes``, ``soft_max_latency_ms``, ``soft_quality_floor``,
    ``max_rounds``), except ``timeout`` (seconds, default 10) which is the
    HTTP timeout.

    Returns a dict: ``{agreement, payload (bytes), actual_bytes,
    representation}``.  Raises :class:`BarterNoDeal` on HTTP 409 and
    :class:`BarterError` on other HTTP failures.
    """
    timeout = kw.pop("timeout", 10)
    base = base_url.rstrip("/")
    offer = {
        "resource_id": resource_id,
        "max_bytes": max_bytes,
        "max_latency_ms": max_latency_ms,
        "quality_floor": quality_floor,
        **kw,
    }
    request = urllib.request.Request(
        f"{base}/negotiate",
        data=json.dumps(offer).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            agreement = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        if exc.code == 409:
            try:
                no_deal = json.loads(body)
            except ValueError:
                no_deal = {"reason": body}
            raise BarterNoDeal(no_deal) from None
        raise BarterError(exc.code, body) from None

    representation = agreement["representation"]
    query = urllib.parse.urlencode({"repr": representation})
    url = f"{base}/resource/{urllib.parse.quote(str(resource_id), safe='')}?{query}"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            payload = response.read()
            served_repr = response.headers.get("X-Barter-Representation", representation)
    except urllib.error.HTTPError as exc:
        raise BarterError(exc.code, exc.read().decode("utf-8", "replace")) from None

    return {
        "agreement": agreement,
        "payload": payload,
        "actual_bytes": len(payload),
        "representation": served_repr,
    }
