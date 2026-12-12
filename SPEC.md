# Barter Protocol — Specification

```
Barter Protocol                                                    GeltraxGT
Internet-Draft-style memo (NOT an IETF document)            December 2026
Category: Experimental / toy protocol
```

> **Status of this memo.** This document is written in the style of an
> RFC for readability only. It is **explicitly not an IETF document**,
> not an RFC, not a standards-track proposal, and has no standing with
> any standards body. It specifies a small experimental protocol built
> for this repository. The binding build contract for the reference
> implementation is `CONTRACT.md`; where this spec and the contract
> disagree, the contract wins and this spec is a bug.

## Abstract

Every request negotiates. Instead of a client asking for a resource and
either receiving the full representation or an error, the client offers
a budget — maximum bytes, maximum latency, and a quality floor — and
the server counter-offers a representation (full / lite / text /
deferred) that fits. If nothing fits the client's opening (soft) ask,
the client concedes stepwise toward, but never past, its hard limits.
The outcome of each request is either an agreement that provably
respects the hard budget, or an honest no-deal naming the binding
constraint. The protocol trades a few small negotiation rounds for
adaptive degradation instead of failure on constrained links.

## Table of contents

1. Introduction
2. Terminology
3. Representation ladder
4. Message formats
5. Negotiation algorithm
6. Utility functions
7. Fairness
8. Budget-respect invariant
9. Security considerations
10. Honest limits
11. References

## 1. Introduction

Conventional content negotiation (for example HTTP `Accept` headers) is
one-shot: the client states preferences, the server picks, and if the
pick is too large for the link the client pays anyway or fails. Barter
makes the trade explicit and per-request:

- The client knows its constraints (metered data, a slow link, a
  deadline, a minimum usable quality) better than the server does.
- The server knows what representations it can produce and what each
  costs to serve.
- Neither side has to reveal more than the numbers in the offer and
  the counter.

The result is a short haggle — typically one round when the opening ask
is already satisfiable — ending in an agreement or a no-deal. A no-deal
is a first-class outcome, not an error: it tells the client exactly
which constraint could not be met and how close the nearest variant
came, so the client can retry with a different budget, defer the
request, or show the user an honest message.

## 2. Terminology

The key words **MUST**, **MUST NOT**, **SHOULD**, and **MAY** in this
document are to be interpreted as in RFC 2119, for precision of
language only; this is not an IETF document (see the status note).

- **Resource** — a named item the server can serve, identified by
  `id`, with a `title` and a `full_bytes` size for its full
  representation.
- **Representation** — one rung of the fixed ladder in Section 3. Each
  representation has a quality in `[0, 1]` and a byte size derived from
  the resource's `full_bytes`.
- **Hard limits** — the client's absolute bounds: `max_bytes`,
  `max_latency_ms`, `quality_floor`. An agreement MUST NOT exceed the
  hard byte or latency limits and MUST NOT go below the hard quality
  floor.
- **Soft limits** — the client's opening ask:
  `soft_max_bytes`, `soft_max_latency_ms`, `soft_quality_floor`. Soft
  limits default to the hard limits. When they are stricter, the
  client concedes from soft toward hard during the haggle, never past
  hard.
- **Offer** — the client's opening (or conceded) budget for one
  resource.
- **Counter** — the server's proposed representation for the current
  budget, with its byte size, estimated latency, quality, and both
  sides' utilities.
- **Concede** — a client move that relaxes one soft limit halfway
  toward its hard limit.
- **Agreement** — the accepted counter, plus the full transcript.
- **No-deal** — the terminal outcome when no representation is
  feasible even at the hard limits.
- **Round** — one offer/counter exchange. A negotiation runs at most
  `max_rounds` rounds (default 6).
- **Transcript** — the ordered list of negotiation events. It is the
  source of truth for demos, benchmarks, and debugging: every number
  behind a decision appears in it.

## 3. Representation ladder

The ladder is fixed. Implementations MUST use exactly these rungs:

| name       | quality | byte factor (of `full_bytes`) |
|------------|--------:|------------------------------:|
| `full`     |    1.00 |                          1.00 |
| `lite`     |    0.65 |                          0.35 |
| `text`     |    0.35 |                          0.08 |
| `deferred` |    0.15 |                          0.01 |

Byte size:

```
bytes_for(resource, representation) = max(64, ceil(full_bytes * factor))
```

The 64-byte floor keeps tiny resources from claiming a zero-byte
representation; even a deferred stub costs something on the wire.

Estimated latency:

```
est_latency_ms = rtt_ms + queue_ms + bytes * 8 / bandwidth_kbps
```

(`bytes * 8` bits divided by kilobits-per-second gives milliseconds.)
`rtt_ms` and `queue_ms` come from the server policy; `bandwidth_kbps`
is the server's current estimate of the link. This is an estimate, not
a guarantee — see Section 10.

`deferred` means "not the content, but a promise": a tiny stub the
client can use to fetch the real representation later, when the budget
allows. It is the last rung before no-deal, and it still has to respect
the hard limits and the quality floor — a client whose floor is 0.3
MUST NOT be silently handed a 0.15-quality stub.

## 4. Message formats

Messages are JSON objects. Field names below are normative for the
reference implementation (`barter/core.py`, Slice A) and its HTTP
layer (`POST /negotiate`, Slice B). Numbers are illustrative.

### 4.1 Offer (client → server)

```json
{
  "resource_id": "field-guide",
  "max_bytes": 300000,
  "max_latency_ms": 3000,
  "quality_floor": 0.3,
  "soft_max_bytes": 180000,
  "soft_max_latency_ms": 2100,
  "soft_quality_floor": 0.5,
  "max_rounds": 6
}
```

`max_bytes`, `max_latency_ms`, and `quality_floor` are the hard
limits. The `soft_*` fields are optional and default to the hard
values. `max_rounds` defaults to 6 and MUST be at least 1.

### 4.2 Counter (server → client)

```json
{
  "representation": "lite",
  "bytes": 280000,
  "est_latency_ms": 1495.0,
  "quality": 0.65,
  "client_utility": 0.61,
  "server_utility": 0.68,
  "round": 1
}
```

A counter is only ever issued for a representation that is feasible
under the client's *current* (possibly still soft) limits — see
Section 5.

### 4.3 Concede (client → server, transcript event)

```json
{
  "round": 2,
  "actor": "client",
  "type": "concede",
  "field": "max_bytes",
  "from": 180000,
  "to": 240000,
  "hard_limit": 300000
}
```

Each concession relaxes exactly one field halfway toward its hard
limit (bytes first, then latency, then quality floor; see Section 5).
A concession MUST NOT cross the hard limit.

### 4.4 Accept / Agreement (terminal)

```json
{
  "resource_id": "field-guide",
  "representation": "lite",
  "bytes": 280000,
  "est_latency_ms": 1495.0,
  "quality": 0.65,
  "rounds": 2,
  "client_utility": 0.61,
  "server_utility": 0.68,
  "fairness": 0.95,
  "transcript": [
    {"round": 1, "actor": "client", "type": "offer",
     "max_bytes": 180000, "max_latency_ms": 2100, "quality_floor": 0.5},
    {"round": 1, "actor": "server", "type": "counter",
     "representation": "text", "bytes": 64000,
     "est_latency_ms": 1120.0, "quality": 0.35},
    {"round": 2, "actor": "client", "type": "concede",
     "field": "max_bytes", "from": 180000, "to": 240000},
    {"round": 2, "actor": "client", "type": "accept",
     "representation": "lite", "bytes": 280000, "quality": 0.65}
  ]
}
```

(The transcript above is abbreviated for readability; a real
transcript carries the numbers behind every event, including
utilities, and the counter that is accepted is the last counter
issued.)

### 4.5 No-deal (terminal)

```json
{
  "resource_id": "field-guide",
  "reason": "no representation fits: even 'text' needs 64000 bytes, over the 50000-byte hard budget",
  "rounds": 4,
  "closest": {
    "representation": "text",
    "bytes": 64000,
    "est_latency_ms": 1120.0,
    "quality": 0.35,
    "client_utility": 0.2,
    "server_utility": 0.55,
    "round": 4
  },
  "transcript": [
    {"round": 4, "actor": "server", "type": "no_deal",
     "reason": "no representation fits within the hard limits"}
  ]
}
```

`reason` is a human-readable string naming the binding
constraint(s). `closest` is the variant nearest to feasible: fewest
violated hard constraints, then highest quality. It MAY be `null` only
if the resource has no variants at all, which the fixed ladder makes
impossible for a well-formed resource. Over HTTP, a no-deal is
returned as `409` with this body; an agreement is `200`.

### 4.6 Transcript events

Every negotiation produces a transcript: a list of event objects, each
with at least `round`, `actor` (`client` or `server`), and `type`,
one of `offer`, `counter`, `concede`, `accept`, `no_deal`, plus the
numbers behind the event. The transcript is deterministic for given
inputs (Section 5, rule 6) and is the source of truth the demo
visualises and the benchmark counts rounds from.

## 5. Negotiation algorithm

1. **Opening offer.** In round 1 the client offers its soft budget,
   asking for the best quality that fits.
2. **Counter.** The server considers every ladder rung that is
   *feasible* under the client's current limits:

   ```
   feasible  <=>  bytes <= current max_bytes
              AND est_latency_ms <= current max_latency_ms
              AND quality >= current quality_floor
   ```

   Among feasible rungs it counters with the one maximising the Nash
   product `client_utility * server_utility` (Section 6). Ties break
   toward higher quality, then fewer bytes. If a feasible counter
   exists, the client accepts it and the negotiation ends in an
   agreement. (The client does not haggle for sport: a feasible
   counter at the current ask is a deal.)
3. **Concession.** If nothing is feasible at the current limits but
   something is feasible at the hard limits, the client concedes one
   field at a time — bytes, then latency, then quality floor — each
   step moving halfway from the current value to the hard limit
   (integer/rounded sensibly, always toward hard, never past it), and
   the server counters again under the relaxed limits. After that
   first pass over the three fields (or when rounds are about to run
   out), a final concession moves every field still short of hard
   directly to its hard limit. This guarantees that a deal feasible
   at the hard limits is always reached within `max_rounds` — halfway
   steps alone would asymptote short of hard and could strand a
   feasible deal. At most `max_rounds` rounds run in total.
4. **Budget respect.** An agreement MUST NEVER exceed the hard
   `max_bytes` or hard `max_latency_ms`, and MUST NEVER go below the
   hard `quality_floor`. This holds regardless of soft values,
   concession order, or round count. See Section 8.
5. **No-deal.** If nothing is feasible even at the hard limits, the
   outcome is a no-deal (Section 4.5) with a reason naming the binding
   constraint(s) and the `closest` variant.
6. **Determinism.** The same resource, offer, and server policy MUST
   produce the same agreement (or no-deal) and the same transcript.
   There is no randomness, clock, or hidden state in the algorithm.

The server policy (`bandwidth_kbps`, `rtt_ms`, `queue_ms`,
`byte_cost`, `quality_value`) shapes the latency estimate and the
server utility. Under load a server SHOULD raise `queue_ms` and/or
lower `bandwidth_kbps`, which makes heavy representations infeasible
or unattractive sooner and pushes agreements down the ladder — load
shedding by haggling rather than by error page.

## 6. Utility functions

Utilities are how each side scores a counter. Both are in `[0, 1]`
-ish, higher is better, and both are deliberately simple (Section 10).

**Client utility** rewards quality and penalises bytes and latency
relative to the client's hard budgets:

```
client_utility = clamp(
    0.65 * quality
  + 0.20 * (1 - bytes / hard_max_bytes)
  + 0.15 * (1 - est_latency_ms / hard_max_latency_ms),
  0, 1)
```

**Server utility** rewards quality delivered and penalises bytes
served, scaled by the policy's `quality_value` and `byte_cost`:

```
server_utility = clamp(
    quality_value * quality
  - byte_cost * (bytes / full_bytes) * 0.25
  + 0.25 * (1 - bytes / full_bytes),
  0, 1)
```

The exact weights are a policy choice of the reference implementation;
what the protocol requires is the shape: client utility increases with
quality and decreases with bytes and latency; server utility increases
with quality delivered and decreases with bytes served, so a server on
a scarce link would rather sell `lite` than `full`. The browser demo
(`web/barter.js`) mirrors these formulas for its labelled simulation;
the Python core is authoritative if the weights ever diverge.

Selection among feasible counters uses the **Nash product**
`client_utility * server_utility`: the counter neither side can
improve on without hurting the other, in the toy sense of these two
functions. Ties break toward higher quality, then fewer bytes.

## 7. Fairness

An agreement reports a `fairness` score: a Jain-style balance of the
two utilities,

```
fairness = 1 - abs(client_utility - server_utility)
               / max(client_utility + server_utility, eps)
```

in `[0, 1]`. A fairness near 1 means both sides got about as much of
what they value; near 0 means one side's utility dwarfs the other's.
Fairness is reported, not optimised directly — the Nash product
already penalises lopsided counters — and it is only as meaningful as
the utility functions behind it (Section 10).

## 8. Budget-respect invariant

The protocol's one absolute guarantee:

> For every agreement, `bytes <= hard max_bytes`,
> `est_latency_ms <= hard max_latency_ms`, and
> `quality >= hard quality_floor`.

Concessions move soft limits toward hard limits and stop there; the
server only counters with rungs feasible under the current limits,
which are always at or inside the hard limits; therefore no reachable
agreement can cross a hard limit. This invariant is the property the
test suite checks across randomised offers, and it is what lets a
client on a metered connection trust the outcome: haggling can only
ever land inside the budget the client declared, or honestly fail.

Note the invariant is about the *estimated* latency and the *declared*
byte size. Actual wire latency varies, and a payload endpoint MUST
serve exactly the agreed number of bytes for the byte half of the
guarantee to mean anything on the wire.

## 9. Security considerations

This is a toy protocol; the considerations below are the honest list
of what it does and does not protect against.

- **Budget lying (client).** A client can declare a tiny budget to
  force a cheap representation, or a huge budget to get `full`. The
  budget is a preference signal, not a credential: the server MUST
  NOT treat a declared budget as authorisation, payment, or proof of
  need, and SHOULD apply its own policy (rate limits, pricing,
  access control) independently of the haggle. Lying gains the liar
  only a different rung of a ladder the server chose to offer.
- **Budget lying (server).** A server can understate bandwidth or
  overstate queue time to push clients down the ladder, or serve
  fewer bytes than agreed. The client can verify the byte count of
  what it received against the agreement and SHOULD treat a mismatch
  as a protocol violation. Quality is not verifiable in this toy
  model — a real deployment would need content addressing or
  signatures per representation.
- **Resource exhaustion.** Negotiation is cheap (four rungs, at most
  `max_rounds` rounds, no allocation proportional to `full_bytes`),
  but a server MUST still bound `max_rounds`, reject absurd offers
  (negative budgets, quality floors outside `[0, 1]`, unknown
  resource ids), and rate-limit negotiation endpoints like any other
  endpoint. The payload endpoint serves `bytes_for` bytes; a client
  that negotiates `full` for a huge resource and fetches it
  repeatedly is just a download client and needs ordinary download
  rate limiting.
- **Deferred-fetch abuse.** The `deferred` rung is a promise to fetch
  later. A deferred stub MUST NOT be a bearer token: redeeming it
  later SHOULD re-run negotiation (budgets and load will have
  changed) and MUST re-check authorisation. Otherwise deferred stubs
  become an unmetered back door around whatever policy the haggle was
  enforcing, and hoarded stubs could be redeemed in a burst.
- **No confidentiality or integrity.** Offers reveal the client's
  constraints (link speed, data cap, deadline), which is fingerprinting
  material. Deployments that care SHOULD run negotiation over TLS and
  SHOULD NOT log offers longer than needed. This spec defines no
  authentication, encryption, or signing.
- **Downgrade pressure.** Because degradation is graceful, an attacker
  who can inflate perceived load (or a server that wants to save
  bandwidth) can silently degrade everyone's quality instead of
  causing visible errors. The transcript is the mitigation available
  here: every agreement records what was asked, what was offered, and
  why, so degradation is at least auditable after the fact.

## 10. Honest limits

- **The utility model is a toy.** Two linear functions with hand-picked
  weights do not capture real user value, real serving cost, or real
  willingness to pay. The Nash product over toy utilities gives a
  defensible-looking answer, not an optimal one. Treat utilities and
  fairness as instrumentation for the demo and benchmark, not as
  economics.
- **Four rungs, fixed.** Real resources degrade along many axes
  (resolution, bitrate, freshness, completeness); a fixed four-rung
  ladder with fixed quality numbers is a cartoon of that space.
- **Latency is estimated, not measured.** `est_latency_ms` assumes a
  constant bandwidth and a known RTT/queue. Real links jitter; an
  agreement inside the latency budget on paper can miss it on the
  wire. The byte budget is exact; the latency budget is a model.
- **Localhost reference implementation.** The reference server is a
  stdlib Python HTTP server meant to run on localhost for the demo and
  tests. It has no TLS, no auth, no persistence, and no production
  hardening. Nothing here has been load-tested or deployed.
- **Payloads are pseudo-content.** The reference payload endpoint
  serves deterministic seeded bytes of exactly the agreed size,
  labelled as such. It demonstrates byte-exact serving, not real
  transcoding or real content.
- **Negotiation overhead is real.** Each round is a round trip. On the
  very constrained links this protocol targets, haggling for six
  rounds can cost more latency than it saves; soft limits close to
  hard limits (or equal to them, for a one-round deal) are the
  pragmatic setting. The benchmark reports mean rounds so this cost
  is visible.
- **Not a standard.** See the status note: not an IETF document, no
  interoperability promise, no versioning story beyond this repo.

## 11. References

- `CONTRACT.md` — the binding build contract for this repository.
- `bench/benchmark.py` — the constrained-bandwidth simulation that
  compares fixed-full, fixed-lite, and barter under one success
  definition.
- `web/` — the static browser demo; its JavaScript negotiation is a
  labelled simulation mirroring Sections 3, 5, and 6.
