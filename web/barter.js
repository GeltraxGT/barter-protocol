"use strict";
/*
 * Barter Protocol demo — labelled simulation.
 *
 * This mirrors the reference core rules (CONTRACT.md / SPEC.md):
 * the fixed representation ladder, byte/latency formulas, client and
 * server utility functions, Nash-product counter selection with
 * quality/bytes tie-breaks, stepwise concessions (bytes, then latency,
 * then quality floor, each halfway to the hard limit, never past it),
 * the budget-respect invariant, and honest no-deal with the closest
 * variant. The Python core (barter/core.py) is authoritative if the
 * utility weights ever diverge.
 */

var LADDER = [
  { name: "full", quality: 1.0, factor: 1.0 },
  { name: "lite", quality: 0.65, factor: 0.35 },
  { name: "text", quality: 0.35, factor: 0.08 },
  { name: "deferred", quality: 0.15, factor: 0.01 }
];
var MAX_ROUNDS = 6;
var RTT_MS = 40;
var QUEUE_MS = 0;

function clamp01(x) { return Math.min(1, Math.max(0, x)); }

function bytesFor(fullBytes, rung) {
  return Math.max(64, Math.ceil(fullBytes * rung.factor));
}

function estLatencyMs(numBytes, bandwidthKbps) {
  return RTT_MS + QUEUE_MS + (numBytes * 8) / bandwidthKbps;
}

function clientUtility(counter, hard) {
  return clamp01(
    0.65 * counter.quality +
    0.2 * (1 - counter.bytes / hard.maxBytes) +
    0.15 * (1 - counter.estLatencyMs / hard.maxLatencyMs)
  );
}

function serverUtility(counter, fullBytes) {
  var byteShare = counter.bytes / fullBytes;
  return clamp01(counter.quality - byteShare * 0.25 + 0.25 * (1 - byteShare));
}

function variants(fullBytes, bandwidthKbps, hard) {
  return LADDER.map(function (rung) {
    var numBytes = bytesFor(fullBytes, rung);
    var counter = {
      representation: rung.name,
      bytes: numBytes,
      estLatencyMs: estLatencyMs(numBytes, bandwidthKbps),
      quality: rung.quality
    };
    counter.clientUtility = clientUtility(counter, hard);
    counter.serverUtility = serverUtility(counter, fullBytes);
    return counter;
  });
}

function feasible(counter, limits) {
  return counter.bytes <= limits.maxBytes &&
    counter.estLatencyMs <= limits.maxLatencyMs &&
    counter.quality >= limits.qualityFloor;
}

function bestCounter(all, limits) {
  var ok = all.filter(function (c) { return feasible(c, limits); });
  if (!ok.length) return null;
  ok.sort(function (a, b) {
    var nash = b.clientUtility * b.serverUtility -
               a.clientUtility * a.serverUtility;
    if (Math.abs(nash) > 1e-12) return nash;
    if (b.quality !== a.quality) return b.quality - a.quality;
    return a.bytes - b.bytes;
  });
  return ok[0];
}

function closestVariant(all, hard) {
  function violations(c) {
    return (c.bytes > hard.maxBytes ? 1 : 0) +
      (c.estLatencyMs > hard.maxLatencyMs ? 1 : 0) +
      (c.quality < hard.qualityFloor ? 1 : 0);
  }
  return all.slice().sort(function (a, b) {
    if (violations(a) !== violations(b)) return violations(a) - violations(b);
    return b.quality - a.quality;
  })[0];
}

function noDealReason(closest, hard) {
  var parts = [];
  if (closest.bytes > hard.maxBytes) {
    parts.push("even '" + closest.representation + "' needs " +
      fmt(closest.bytes) + " bytes, over the " + fmt(hard.maxBytes) +
      "-byte hard budget");
  }
  if (closest.estLatencyMs > hard.maxLatencyMs) {
    parts.push("'" + closest.representation + "' would take about " +
      fmt(Math.round(closest.estLatencyMs)) + " ms, over the " +
      fmt(hard.maxLatencyMs) + " ms hard cap at this bandwidth");
  }
  if (closest.quality < hard.qualityFloor) {
    parts.push("the best rung that fits the other limits, '" +
      closest.representation + "', has quality " +
      closest.quality.toFixed(2) + ", below the " +
      hard.qualityFloor.toFixed(2) + " quality floor");
  }
  return "No representation fits the hard limits: " +
    (parts.length ? parts.join("; ") : "no rung is feasible") + ".";
}

/*
 * Run one negotiation. Returns { outcome, events } where events is the
 * transcript: offer / counter / concede / accept / no_deal, each with
 * round, actor, type and the numbers behind it.
 */
function negotiate(fullBytes, bandwidthKbps, hard) {
  var all = variants(fullBytes, bandwidthKbps, hard);
  var current = {
    maxBytes: Math.max(64, Math.floor(hard.maxBytes * 0.6)),
    maxLatencyMs: Math.round(hard.maxLatencyMs * 0.7),
    qualityFloor: Math.min(1, hard.qualityFloor + 0.2)
  };
  var events = [];
  var concedeOrder = ["maxBytes", "maxLatencyMs", "qualityFloor"];
  var conceded = {};

  for (var round = 1; round <= MAX_ROUNDS; round++) {
    events.push({
      round: round, actor: "client",
      type: round === 1 ? "offer" : "offer",
      maxBytes: current.maxBytes,
      maxLatencyMs: current.maxLatencyMs,
      qualityFloor: current.qualityFloor,
      text: "Round " + round + " offer: at most " + fmt(current.maxBytes) +
        " bytes, at most " + fmt(current.maxLatencyMs) +
        " ms, quality at least " + current.qualityFloor.toFixed(2) + "."
    });

    var counter = bestCounter(all, current);
    if (counter) {
      events.push({
        round: round, actor: "server", type: "counter",
        representation: counter.representation, bytes: counter.bytes,
        estLatencyMs: counter.estLatencyMs, quality: counter.quality,
        clientUtility: counter.clientUtility,
        serverUtility: counter.serverUtility,
        text: "Round " + round + " counter: '" + counter.representation +
          "' — " + fmt(counter.bytes) + " bytes, about " +
          fmt(Math.round(counter.estLatencyMs)) + " ms, quality " +
          counter.quality.toFixed(2) + " (client utility " +
          counter.clientUtility.toFixed(2) + ", server utility " +
          counter.serverUtility.toFixed(2) + ")."
      });
      var fairness = 1 - Math.abs(counter.clientUtility -
        counter.serverUtility) /
        Math.max(counter.clientUtility + counter.serverUtility, 1e-9);
      events.push({
        round: round, actor: "client", type: "accept",
        representation: counter.representation,
        text: "Round " + round + " accept: '" + counter.representation +
          "' fits the budget. Deal."
      });
      return {
        outcome: {
          kind: "agreement", representation: counter.representation,
          bytes: counter.bytes, estLatencyMs: counter.estLatencyMs,
          quality: counter.quality, rounds: round,
          clientUtility: counter.clientUtility,
          serverUtility: counter.serverUtility, fairness: fairness
        },
        events: events
      };
    }

    events.push({
      round: round, actor: "server", type: "counter",
      representation: null,
      text: "Round " + round + " counter: nothing on the ladder fits " +
        "that ask."
    });

    var atHard = current.maxBytes >= hard.maxBytes &&
      current.maxLatencyMs >= hard.maxLatencyMs &&
      current.qualityFloor <= hard.qualityFloor;
    if (atHard || round === MAX_ROUNDS) break;

    /* Concede one field halfway to hard: bytes, then latency, then
       quality floor. After that first pass (or when rounds are about
       to run out) the final concession moves every field still short
       of hard directly to its hard limit, so a deal that is feasible
       at the hard limits is always reached within max_rounds.
       Concessions never cross hard. */
    var labels = { maxBytes: "byte budget", maxLatencyMs: "latency cap",
                   qualityFloor: "quality floor" };
    function isShort(f) {
      return f === "qualityFloor" ? current[f] > hard[f]
                                  : current[f] < hard[f];
    }
    function fmtField(f, v) {
      return f === "qualityFloor" ? v.toFixed(2) : fmt(v);
    }
    var firstPassDone = concedeOrder.every(function (f) {
      return conceded[f] || !isShort(f);
    });
    if (firstPassDone || round >= MAX_ROUNDS - 1) {
      concedeOrder.forEach(function (f) {
        if (!isShort(f)) return;
        events.push({
          round: round, actor: "client", type: "concede", field: f,
          from: current[f], to: hard[f],
          text: "Round " + round + " concede (final): " + labels[f] + " " +
            fmtField(f, current[f]) + " -> " + fmtField(f, hard[f]) +
            " (hard limit reached)."
        });
        current[f] = hard[f];
        conceded[f] = true;
      });
      continue;
    }
    var field = null;
    for (var i = 0; i < concedeOrder.length; i++) {
      if (isShort(concedeOrder[i]) && !conceded[concedeOrder[i]]) {
        field = concedeOrder[i];
        break;
      }
    }
    if (!field) break;
    conceded[field] = true;
    var from = current[field];
    var to;
    if (field === "qualityFloor") {
      to = Math.max(hard[field], from - (from - hard[field]) / 2);
    } else {
      to = Math.min(hard[field], Math.ceil(from + (hard[field] - from) / 2));
    }
    current[field] = to;
    events.push({
      round: round, actor: "client", type: "concede", field: field,
      from: from, to: to,
      text: "Round " + round + " concede: " + labels[field] + " " +
        fmtField(field, from) + " -> " + fmtField(field, to) +
        " (hard limit " + fmtField(field, hard[field]) + ")."
    });
  }

  var closest = closestVariant(all, hard);
  var reason = noDealReason(closest, hard);
  events.push({
    round: Math.min(round, MAX_ROUNDS), actor: "server", type: "no_deal",
    reason: reason,
    text: "No deal. " + reason
  });
  return {
    outcome: {
      kind: "no_deal", reason: reason, rounds: Math.min(round, MAX_ROUNDS),
      closest: closest
    },
    events: events
  };
}

function fmt(n) {
  return Number(n).toLocaleString("en-US");
}

/* ---------- UI wiring ---------- */

function el(id) { return document.getElementById(id); }

var SLIDERS = [
  { id: "resource-size", out: "resource-size-value",
    format: function (v) { return fmt(v) + " bytes"; } },
  { id: "max-bytes", out: "max-bytes-value",
    format: function (v) { return fmt(v) + " bytes"; } },
  { id: "bandwidth", out: "bandwidth-value",
    format: function (v) { return fmt(v) + " kbps"; } },
  { id: "max-latency", out: "max-latency-value",
    format: function (v) { return fmt(v) + " ms"; } },
  { id: "quality-floor", out: "quality-floor-value",
    format: function (v) { return Number(v).toFixed(2); } }
];

function refreshOutputs() {
  SLIDERS.forEach(function (s) {
    el(s.out).textContent = s.format(el(s.id).value);
  });
}

function reducedMotion() {
  return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

var revealTimer = null;

function renderEvent(event) {
  var item = document.createElement("li");
  var type = document.createElement("span");
  type.className = "event-type";
  type.textContent = event.type.replace("_", " ") + " · ";
  item.appendChild(type);
  item.appendChild(document.createTextNode(event.text));
  el(event.actor === "client" ? "client-events" : "server-events")
    .appendChild(item);

  var line = document.createElement("li");
  line.textContent = "[" + event.actor + "] " + event.text;
  el("transcript-list").appendChild(line);
}

function renderOutcome(outcome) {
  var banner = el("outcome-banner");
  banner.className = "outcome-banner " +
    (outcome.kind === "agreement" ? "agreement" : "no-deal");
  var title = document.createElement("p");
  title.className = "outcome-title";
  var detail = document.createElement("p");
  if (outcome.kind === "agreement") {
    title.textContent = "✓ Agreement: '" + outcome.representation + "'";
    detail.textContent = fmt(outcome.bytes) + " bytes, about " +
      fmt(Math.round(outcome.estLatencyMs)) + " ms estimated, quality " +
      outcome.quality.toFixed(2) + ", struck in " + outcome.rounds +
      (outcome.rounds === 1 ? " round" : " rounds") +
      ". Client utility " + outcome.clientUtility.toFixed(2) +
      ", server utility " + outcome.serverUtility.toFixed(2) +
      ", fairness " + outcome.fairness.toFixed(2) +
      ". Inside every hard limit — budget respect holds.";
  } else {
    title.textContent = "✕ No deal";
    detail.textContent = outcome.reason + " Closest rung: '" +
      outcome.closest.representation + "' (" + fmt(outcome.closest.bytes) +
      " bytes, about " + fmt(Math.round(outcome.closest.estLatencyMs)) +
      " ms, quality " + outcome.closest.quality.toFixed(2) +
      "). Loosen a hard limit and run it again.";
  }
  banner.textContent = "";
  banner.appendChild(title);
  banner.appendChild(detail);
}

function runNegotiation() {
  var hard = {
    maxBytes: Number(el("max-bytes").value),
    maxLatencyMs: Number(el("max-latency").value),
    qualityFloor: Number(el("quality-floor").value)
  };
  var result = negotiate(
    Number(el("resource-size").value),
    Number(el("bandwidth").value),
    hard
  );

  el("client-events").textContent = "";
  el("server-events").textContent = "";
  el("transcript-list").textContent = "";
  var banner = el("outcome-banner");
  banner.className = "outcome-banner";
  banner.innerHTML = "<p>Haggling…</p>";

  var button = el("run-negotiation");
  if (revealTimer) { clearInterval(revealTimer); revealTimer = null; }

  if (reducedMotion()) {
    result.events.forEach(renderEvent);
    renderOutcome(result.outcome);
    return;
  }

  button.disabled = true;
  var index = 0;
  revealTimer = setInterval(function () {
    if (index < result.events.length) {
      renderEvent(result.events[index]);
      index += 1;
    } else {
      clearInterval(revealTimer);
      revealTimer = null;
      renderOutcome(result.outcome);
      button.disabled = false;
      button.focus();
    }
  }, 650);
}

function loadBenchmark() {
  var status = el("benchmark-status");
  fetch("../bench/results.json")
    .then(function (response) {
      if (!response.ok) throw new Error("HTTP " + response.status);
      return response.json();
    })
    .then(function (results) {
      var body = el("benchmark-body");
      body.textContent = "";
      Object.keys(results.contenders).forEach(function (name) {
        var m = results.contenders[name];
        var row = document.createElement("tr");
        [name,
         (m.success_rate * 100).toFixed(1) + "%",
         Number(m.mean_quality).toFixed(3),
         fmt(Math.round(m.mean_bytes)),
         Number(m.mean_rounds).toFixed(2)
        ].forEach(function (cell) {
          var td = document.createElement("td");
          td.textContent = cell;
          row.appendChild(td);
        });
        body.appendChild(row);
      });
      el("benchmark-table").hidden = false;
      status.textContent = "Seed " + results.seed + ", " +
        fmt(results.requests) + " requests. " +
        (results.success_definition || "");
    })
    .catch(function () {
      el("benchmark-table").hidden = true;
      status.textContent = "Benchmark results are not available yet " +
        "(bench/results.json could not be loaded). Run " +
        "python3 bench/benchmark.py in the repository to generate them; " +
        "the table will appear here. No numbers are shown rather than " +
        "invented ones.";
    });
}

function init() {
  SLIDERS.forEach(function (s) {
    el(s.id).addEventListener("input", refreshOutputs);
  });
  refreshOutputs();
  el("run-negotiation").addEventListener("click", runNegotiation);
  el("loading-state").hidden = true;
  el("app").hidden = false;
  loadBenchmark();
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", init);
} else {
  init();
}
