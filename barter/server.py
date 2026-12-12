"""HTTP layer for the Barter Protocol (Slice B).

Endpoints:
    POST /negotiate            JSON Offer -> 200 Agreement / 409 NoDeal
                               (400 on malformed JSON or invalid fields,
                                404 on unknown resource_id)
    GET  /resource/<id>?repr=<name>
                               deterministic pseudo-content payload of
                               exactly ``bytes_for(resource, repr)`` bytes,
                               headers ``X-Barter-Representation`` and
                               ``X-Barter-Quality``; 404 unknown id/repr.
                               ``repr`` defaults to ``full`` when omitted.
    GET  /health               ``{"ok": true}``

``resources`` may be a dict mapping id -> Resource, or an iterable of
Resource objects (keyed by their ``id``).  Dict values that are plain
dicts with ``title``/``full_bytes`` are also coerced to Resource.
When ``resources`` is None, a small set of demo resources is served.

Payload content is deterministic pseudo-content seeded by resource id +
representation name, labelled as such in its first bytes.  It is not real
resource content.
"""

from __future__ import annotations

import hashlib
import json
import math
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

from . import core as _core
from .core import Offer, Resource, ServerPolicy, negotiate

# Optional helpers: use core's if present, else fall back to the contract
# ladder so this module does not fork the API.
Agreement = getattr(_core, "Agreement", None)
NoDeal = getattr(_core, "NoDeal", None)

# Contract ladder: name -> (quality, byte factor of full_bytes).
_LADDER = {
    "full": (1.00, 1.00),
    "lite": (0.65, 0.35),
    "text": (0.35, 0.08),
    "deferred": (0.15, 0.01),
}

_OFFER_FIELDS = (
    "resource_id",
    "max_bytes",
    "max_latency_ms",
    "quality_floor",
    "soft_max_bytes",
    "soft_max_latency_ms",
    "soft_quality_floor",
    "max_rounds",
)
_REQUIRED_OFFER_FIELDS = ("resource_id", "max_bytes", "max_latency_ms", "quality_floor")


def default_resources() -> dict:
    """Demo resources served when none are supplied."""
    demo = [
        Resource(id="article", title="Demo article", full_bytes=120_000),
        Resource(id="photo", title="Demo photo", full_bytes=2_400_000),
        Resource(id="dashboard", title="Demo dashboard", full_bytes=480_000),
        Resource(id="note", title="Demo note", full_bytes=8_000),
    ]
    return {r.id: r for r in demo}


def _normalise_resources(resources) -> dict:
    if resources is None:
        return default_resources()
    if isinstance(resources, dict):
        items = resources.items()
    else:  # iterable of Resource
        items = ((getattr(r, "id", None), r) for r in resources)
    normalised = {}
    for key, value in items:
        if isinstance(value, dict):
            value = Resource(
                id=value.get("id", key),
                title=value.get("title", str(key)),
                full_bytes=value["full_bytes"],
            )
        rid = getattr(value, "id", None) or key
        normalised[str(rid)] = value
    return normalised


def _variant_info(resource, representation: str):
    """Return (quality, byte_count) for a representation, or None if unknown."""
    variants = getattr(_core, "variants", None)
    if callable(variants):
        try:
            for entry in variants(resource):
                if isinstance(entry, dict):
                    name = entry.get("representation") or entry.get("name")
                    if name == representation:
                        return float(entry["quality"]), int(entry["bytes"])
                else:
                    name = getattr(entry, "representation", None) or getattr(
                        entry, "name", None
                    )
                    if name == representation:
                        return float(entry.quality), int(entry.bytes)
        except Exception:
            pass  # fall through to ladder/bytes_for below
    if representation not in _LADDER:
        return None
    quality, factor = _LADDER[representation]
    bytes_for = getattr(_core, "bytes_for", None)
    if callable(bytes_for):
        try:
            return quality, int(bytes_for(resource, representation))
        except TypeError:
            pass
    return quality, max(64, math.ceil(resource.full_bytes * factor))


def _payload(resource_id: str, representation: str, size: int) -> bytes:
    """Deterministic pseudo-content of exactly ``size`` bytes."""
    label = f"barter:{resource_id}:{representation}:pseudo-content\n".encode()
    if size <= len(label):
        return label[:size]
    out = bytearray(label)
    counter = 0
    seed = f"{resource_id}\0{representation}".encode()
    while len(out) < size:
        out.extend(hashlib.sha256(seed + counter.to_bytes(4, "big")).digest())
        counter += 1
    return bytes(out[:size])


def _is_no_deal(result) -> bool:
    if NoDeal is not None and isinstance(result, NoDeal):
        return True
    if Agreement is not None and isinstance(result, Agreement):
        return False
    # Duck-typing fallback: NoDeal carries a reason, Agreement does not.
    return hasattr(result, "reason") and not hasattr(result, "representation")


def _to_dict(result) -> dict:
    to_dict = getattr(result, "to_dict", None)
    if callable(to_dict):
        return to_dict()
    if isinstance(result, dict):
        return result
    raise TypeError(f"negotiate() returned unserialisable {type(result)!r}")


def make_server(host="127.0.0.1", port=0, resources=None, policy=None):
    """Create (but do not start) a ThreadingHTTPServer for Barter.

    ``resources``: dict id -> Resource, iterable of Resource, or None for
    demo resources.  ``policy``: ServerPolicy, or None for defaults.
    Call ``serve_forever()`` (typically in a thread) to run it.
    """
    resource_map = _normalise_resources(resources)
    server_policy = policy if policy is not None else ServerPolicy()

    class Handler(BaseHTTPRequestHandler):
        server_version = "Barter/0.1"

        def log_message(self, format, *args):  # keep test/demo output clean
            pass

        # -- helpers -----------------------------------------------------
        def _send_json(self, status: int, obj: dict) -> None:
            body = json.dumps(obj).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _error(self, status: int, message: str) -> None:
            self._send_json(status, {"error": message})

        # -- routes ------------------------------------------------------
        def do_GET(self):
            parsed = urlparse(self.path)
            if parsed.path == "/health":
                self._send_json(200, {"ok": True})
                return
            if parsed.path.startswith("/resource/"):
                self._get_resource(parsed)
                return
            self._error(404, f"unknown path: {parsed.path}")

        def _get_resource(self, parsed) -> None:
            resource_id = unquote(parsed.path[len("/resource/"):])
            if not resource_id or "/" in resource_id:
                self._error(404, f"unknown resource: {resource_id!r}")
                return
            resource = resource_map.get(resource_id)
            if resource is None:
                self._error(404, f"unknown resource: {resource_id!r}")
                return
            representation = parse_qs(parsed.query).get("repr", ["full"])[0]
            info = _variant_info(resource, representation)
            if info is None:
                self._error(404, f"unknown representation: {representation!r}")
                return
            quality, size = info
            body = _payload(resource_id, representation, size)
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Barter-Representation", representation)
            self.send_header("X-Barter-Quality", f"{quality:.2f}")
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            parsed = urlparse(self.path)
            if parsed.path != "/negotiate":
                self._error(404, f"unknown path: {parsed.path}")
                return
            length = self.headers.get("Content-Length")
            try:
                raw = self.rfile.read(int(length)) if length else b""
                data = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                self._error(400, "malformed JSON body")
                return
            if not isinstance(data, dict):
                self._error(400, "offer must be a JSON object")
                return
            missing = [f for f in _REQUIRED_OFFER_FIELDS if f not in data]
            if missing:
                self._error(400, f"missing offer fields: {', '.join(missing)}")
                return
            kwargs = {f: data[f] for f in _OFFER_FIELDS if f in data}
            try:
                if not isinstance(kwargs["resource_id"], str):
                    raise TypeError("resource_id must be a string")
                for field in ("max_bytes", "max_latency_ms", "quality_floor"):
                    value = kwargs[field]
                    if isinstance(value, bool) or not isinstance(value, (int, float)):
                        raise TypeError(f"{field} must be a number")
                    if value < 0:
                        raise ValueError(f"{field} must be >= 0")
                offer = Offer(**kwargs)
            except (TypeError, ValueError) as exc:
                self._error(400, f"invalid offer: {exc}")
                return
            resource = resource_map.get(offer.resource_id)
            if resource is None:
                self._error(404, f"unknown resource: {offer.resource_id!r}")
                return
            result = negotiate(resource, offer, server_policy)
            self._send_json(409 if _is_no_deal(result) else 200, _to_dict(result))

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    return server
