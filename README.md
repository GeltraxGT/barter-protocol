# Barter Protocol

**Every request negotiates.** The client offers a budget — max bytes, max
latency, quality floor — the server counter-offers a representation
(full / lite / text-only / deferred), concessions move stepwise from a
soft opening ask toward hard limits, and an agreement is struck per
request. Adaptive degradation instead of errors: when the full
representation cannot fit, haggle down to something that can — or reach
an honest no-deal that names the binding constraint.

![Haggling to an agreement](docs/screenshots/haggling.gif)

**Live demo:** https://geltraxgt.github.io/barter-protocol/ — set your
constraints, watch client and server haggle round by round.
**Spec:** [SPEC.md](SPEC.md) (RFC-style, explicitly not an IETF document).

Part of the out-of-box connections series: new ways for clients and
servers to talk, built as small production-style examples with honest
benchmarks and honest limits.

## How it works

| representation | quality | bytes (of full) |
|---|---:|---:|
| full | 1.00 | 100% |
| lite | 0.65 | 35% |
| text | 0.35 | 8% |
| deferred | 0.15 | 1% |

1. **Offer** — the client opens stricter than its hard limits
   (soft budget), asking for the best quality that fits.
2. **Counter** — the server picks the feasible rung maximising the Nash
   product of both utilities: the client rewards quality and penalises
   bytes/latency against its budgets; the server rewards quality
   delivered and penalises bytes served, harder when bandwidth is scarce.
3. **Concede** — if nothing fits the soft ask but something fits the
   hard limits, the client concedes one dimension at a time (bytes →
   latency → quality floor), halfway to hard, with a final concession
   that closes any hard-feasible deal within the round limit.
4. **Accept or no-deal** — an agreement *never* exceeds the hard byte
   or latency budget and *never* drops below the hard quality floor.
   If no rung fits even at hard limits, the result is a `NoDeal` naming
   the violated constraints and the closest rung. No silent downgrade,
   no error page pretending to be content.

Every step lands in a transcript (`offer` / `counter` / `concede` /
`accept` / `no_deal`) — the demo and benchmark are driven by it.

![Agreement struck](docs/screenshots/haggling-agreement.png)
![Honest no-deal](docs/screenshots/haggling-no-deal.png)

## Quickstart

Python 3.10+, standard library only.

```python
from barter import Resource, Offer, ServerPolicy, negotiate

story = Resource(id="story", title="Story", full_bytes=800_000)
offer = Offer(resource_id="story", max_bytes=300_000, max_latency_ms=3000,
              quality_floor=0.3, soft_max_bytes=180_000,
              soft_max_latency_ms=2100, soft_quality_floor=0.5)
deal = negotiate(story, offer, ServerPolicy(bandwidth_kbps=512))
# Agreement: 'text', 64,000 bytes, ~1,020 ms estimated, quality 0.35,
# inside every hard limit.
```

Over HTTP (negotiate, then fetch the agreed representation):

```python
import threading
from barter.server import make_server
from barter.client import fetch, BarterNoDeal

srv = make_server("127.0.0.1", 0)          # demo resources built in
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{srv.server_address[1]}"

res = fetch(base, "article", max_bytes=300_000,
            max_latency_ms=5000, quality_floor=0.3)
print(res["representation"], res["actual_bytes"])   # full 120000

try:
    fetch(base, "photo", max_bytes=1000, max_latency_ms=5000,
          quality_floor=0.95)
except BarterNoDeal as e:
    print(e.no_deal["reason"])   # names the binding constraints
```

Endpoints: `POST /negotiate` (200 Agreement / 409 NoDeal),
`GET /resource/<id>?repr=<name>` (deterministic pseudo-content, exactly
the agreed byte count), `GET /health`.

## Benchmark

Constrained-bandwidth simulation, seed 20261212, 2,000 requests:
resources 20 KB–2 MB, bandwidth 56 kbps–20 Mbps weighted toward
constrained links, hard budgets 2–120% of full size. Success is defined
identically for every contender: served representation fits hard
max_bytes **and** estimated latency fits the hard cap **and** quality
meets the floor. Reproduce with `python3 bench/benchmark.py`
(raw data in [bench/results.json](bench/results.json)).

| contender | success | mean quality | mean bytes | bytes/all | mean rounds |
|---|---:|---:|---:|---:|---:|
| fixed-full | 6.6% | 1.000 | 235,867 | 440,083 | 0.00 |
| fixed-lite | 32.1% | 0.650 | 90,116 | 154,030 | 0.00 |
| **barter** | **48.4%** | 0.554 | 73,615 | **35,666** | 5.00 |

Honest reading: barter serves **7× more requests than fixed-full and
1.5× more than fixed-lite** under constraint, at a quarter of
fixed-lite's bytes across all requests — because it also serves text and
deferred rungs, and serves *nothing* on an honest no-deal instead of
blowing the budget. The trade is visible too: mean quality of successes
is lower (0.554 vs lite's 0.650) precisely because more of the hard
requests succeed at lower rungs, and haggling costs ~5 rounds of
transcript (in a real deployment those rounds must be pipelined or
cached per session, or they eat the latency they save — see SPEC §10).
48.4% is also the ceiling: it equals the share of requests where any
rung was feasible at hard limits. Barter finds every feasible deal;
it cannot invent bandwidth.

## Tests

```sh
python3 -m unittest discover -s tests -v
```

43 tests: negotiation convergence, a 2,000-trial randomised
budget-respect sweep (every agreement inside hard limits), no-deal
path, determinism, degradation, HTTP round trip + 409, web contract.
CI on Python 3.10 + 3.12.

## Honest limits

- The utility model is a toy: quality is a single scalar per rung, and
  the weights are chosen, not learned from users.
- Latency is *estimated* from bandwidth, not measured; localhost only.
- Payloads are deterministic pseudo-content of the agreed size, not
  real transcoding — representations are modelled, not produced.
- The demo is a labelled in-browser simulation mirroring the core
  rules; round counts can differ slightly from the Python core.
- No auth, no encryption, no defence against a client lying about its
  budget to extract priority — SPEC §9 discusses, does not solve.
- Per-request haggling has a round-trip cost the benchmark counts as
  rounds, not milliseconds.

## What it could become

- Session-level agreements: haggle once, reuse the deal for a stream of
  requests until conditions change.
- Learned utilities: fit client/server weights from real abandonment
  and cost data instead of hand-chosen constants.
- Barter as a content-negotiation layer over HTTP/3 or Pulse-style
  framing, with the transcript as a cacheable header.
- Multi-resource bundles: one negotiation for a page's whole asset
  graph, allocating the byte budget where quality matters most.
- Server-side load pricing: byte_cost floats with real congestion, so
  degradation is graceful under flash crowds instead of 503s.

MIT licence.
