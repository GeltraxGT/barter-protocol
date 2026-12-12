# Barter Protocol — binding build contract

Owner: GeltraxGT only. Never touch Geltrax69. Real PRs/issues, honest dates,
no backdating/farming. Python 3.10+ stdlib only. MIT.

## Idea
Every request negotiates. The client offers a budget (max bytes, max latency,
quality floor); the server counter-offers a representation
(full / lite / text-only / deferred); an agreement is struck per request.
Adaptive degradation instead of errors: when the full representation cannot
fit, haggle down to something that can — or reach an honest no-deal.

## Representations (fixed ladder)
| name     | quality | byte factor (of full_bytes) |
|----------|--------:|----------------------------:|
| full     |    1.00 |                        1.00 |
| lite     |    0.65 |                        0.35 |
| text     |    0.35 |                        0.08 |
| deferred |    0.15 |                        0.01 |

`bytes_for(resource, repr) = max(64, ceil(full_bytes * factor))`.
Estimated latency: `est_latency_ms = rtt_ms + bytes * 8 / (bandwidth_kbps) `
(bytes*8 bits / kbps = ms), plus server `queue_ms`.

## Core API (Slice A: `barter/core.py`, exported from `barter/__init__.py`)
Dataclasses (all JSON-serialisable via `to_dict()`):
- `Resource(id: str, title: str, full_bytes: int)`
- `Offer(resource_id, max_bytes, max_latency_ms, quality_floor,
  soft_max_bytes=None, soft_max_latency_ms=None, soft_quality_floor=None,
  max_rounds=6)` — soft values default to hard values; opening ask uses soft,
  concessions move toward (never past) hard limits.
- `Counter(representation, bytes, est_latency_ms, quality,
  client_utility, server_utility, round)`
- `Agreement(resource_id, representation, bytes, est_latency_ms, quality,
  rounds, transcript: list[dict], client_utility, server_utility, fairness)`
- `NoDeal(resource_id, reason, rounds, transcript, closest: Counter | None)`
- `ServerPolicy(bandwidth_kbps=1000.0, rtt_ms=20.0, queue_ms=0.0,
  byte_cost=1.0, quality_value=1.0)` — server prefers selling quality
  cheaply in bytes; load raises queue_ms / lowers bandwidth.

Functions:
- `variants(resource) -> list[Counter-ready dicts]` or equivalent helper
  exposing name/quality/bytes for the ladder.
- `client_utility(counter, offer) -> float` in [0,1]-ish: rewards quality,
  penalises bytes/latency relative to hard budgets.
- `server_utility(counter, policy) -> float`: rewards quality delivered,
  penalises bytes served (byte_cost) — server would rather sell lite than
  full when bandwidth is scarce.
- `negotiate(resource, offer, policy=None) -> Agreement | NoDeal`

Negotiation rules (binding):
1. Alternating transcript events: `offer`, `counter`, `concede`, `accept`,
   `no_deal` — each a dict with at least `round`, `actor`, `type`, and the
   numbers behind it. Transcript is the demo/benchmark source of truth.
2. Round 1: client offers soft budget asking for the best quality that fits.
   Server counters with the feasible variant maximising the Nash product
   `client_utility * server_utility` (ties: higher quality, fewer bytes).
   Feasible = bytes <= current max_bytes AND est_latency <= current
   max_latency AND quality >= current quality_floor.
3. If nothing is feasible at soft limits but something is feasible at hard
   limits, the client concedes stepwise (bytes, then latency, then quality
   floor — each step halfway to hard, integer/rounded sensibly) and the
   server counters again. At most `max_rounds` rounds total.
4. Agreement NEVER exceeds hard max_bytes / hard max_latency and NEVER
   goes below hard quality_floor. Budget respect is absolute.
5. If nothing is feasible even at hard limits: `NoDeal` with a human
   reason naming the binding constraint(s) and `closest` = the variant
   nearest to feasible (fewest violated constraints, then highest quality).
6. Deterministic: same inputs -> same agreement and transcript.
7. `fairness` on Agreement: Jain-style balance of the two utilities,
   `1 - abs(cu - su) / max(cu + su, eps)` or documented equivalent in [0,1].

## HTTP layer (Slice B: `barter/server.py`, `barter/client.py`)
- `make_server(host, port, resources, policy)` -> ThreadingHTTPServer.
  - `POST /negotiate` JSON Offer -> 200 Agreement JSON, or 409 NoDeal JSON.
  - `GET /resource/<id>?repr=<name>` -> deterministic payload of exactly
    `bytes_for` bytes (seeded by resource id + repr), headers
    `X-Barter-Representation`, `X-Barter-Quality`. Unknown id/repr -> 404.
  - `GET /health` -> `{"ok": true}`.
- `fetch(base_url, resource_id, max_bytes, max_latency_ms, quality_floor,
  **kw)` in client: negotiate, then GET the agreed representation; returns
  dict with agreement + payload bytes + actual byte count. Raises
  `BarterNoDeal` (carrying the NoDeal dict) on 409.
- Payload content: deterministic pseudo-content (seeded), labelled as such.

## Spec, benchmark, demo (Slice C)
- `SPEC.md`: RFC-style (abstract, terminology, message formats offer/
  counter/accept/no-deal, utility functions, fairness, security
  considerations, honest limits). Explicitly not an IETF document.
- `bench/benchmark.py`: constrained-bandwidth simulation, deterministic
  seed. Workloads: many requests with varied budgets/bandwidths/resources.
  Contenders: fixed-full, fixed-lite, barter. Metrics per contender:
  success rate (served within hard budget+latency+floor), mean quality of
  successes, mean bytes, mean rounds (barter). Writes `bench/results.json`
  and prints a table. Success definition identical for all contenders.
- `web/`: static demo, no external resources, loading state first.
  Haggling visualised: client vs server panels, animated offer/counter
  rounds, sliders for budget/bandwidth/quality floor, outcome banner
  (agreement representation or honest no-deal), benchmark table loaded
  from `../bench/results.json` with labelled fallback if fetch fails.
  JS negotiation mirrors core rules (same ladder/utilities) — labelled
  simulation. Keyboard accessible, reduced-motion respected.
- Root `index.html` redirects to `web/`.

## Tests
unittest, Python 3.10 + 3.12 CI. Must cover: negotiation convergence
(agreement reached when feasible), budget respect (never exceeds hard
limits across randomised offers), no-deal path (infeasible -> NoDeal with
reason + closest), determinism, degradation (tight budget -> lite/text/
deferred rather than error), HTTP negotiate+fetch round trip, no-deal
409, web contract (files exist, no external URLs, required ids/labels).

## Integration (coordinator)
Run benchmark for real, commit `bench/results.json`, screenshots + GIF of
demo haggling (agreement + no-deal states), full README (design, benchmark
table with honest reading, quickstart, honest limits, "What it could
become", series framing), Pages enabled from main, live 200 verified,
fresh-clone tests + CI green on final main.
