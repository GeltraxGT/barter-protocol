"""Tests for the Barter Protocol negotiation core (Slice A)."""

import json
import math
import random
import unittest

from barter import (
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
    fairness,
    negotiate,
    server_utility,
    variants,
)


def make_resource(full_bytes=100_000):
    return Resource(id="doc", title="Document", full_bytes=full_bytes)


class LadderTests(unittest.TestCase):
    def test_representation_ladder_is_fixed(self):
        self.assertEqual(
            REPRESENTATIONS,
            {
                "full": {"quality": 1.00, "byte_factor": 1.00},
                "lite": {"quality": 0.65, "byte_factor": 0.35},
                "text": {"quality": 0.35, "byte_factor": 0.08},
                "deferred": {"quality": 0.15, "byte_factor": 0.01},
            },
        )

    def test_bytes_for_formula_and_floor(self):
        resource = make_resource(100_001)
        self.assertEqual(bytes_for(resource, "full"), 100_001)
        self.assertEqual(bytes_for(resource, "lite"), math.ceil(100_001 * 0.35))
        self.assertEqual(bytes_for(resource, "text"), math.ceil(100_001 * 0.08))
        self.assertEqual(bytes_for(resource, "deferred"), math.ceil(100_001 * 0.01))
        # Minimum payload is 64 bytes however small the resource.
        tiny = make_resource(100)
        self.assertEqual(bytes_for(tiny, "deferred"), 64)
        self.assertEqual(bytes_for(tiny, "text"), 64)
        with self.assertRaises(ValueError):
            bytes_for(resource, "hologram")

    def test_est_latency_formula(self):
        policy = ServerPolicy(bandwidth_kbps=1000.0, rtt_ms=20.0, queue_ms=5.0)
        # 125_000 bytes * 8 / 1000 kbps = 1000 ms, plus rtt + queue.
        self.assertEqual(est_latency_ms(125_000, policy), 1025.0)
        self.assertEqual(est_latency_ms(0, policy), 25.0)

    def test_variants_expose_ladder(self):
        ladder = variants(make_resource())
        self.assertEqual(
            [v["representation"] for v in ladder],
            ["full", "lite", "text", "deferred"],
        )
        for variant in ladder:
            self.assertEqual(variant["name"], variant["representation"])
            self.assertEqual(
                variant["bytes"], bytes_for(make_resource(), variant["name"])
            )
            self.assertIn("quality", variant)
            self.assertIn("est_latency_ms", variant)


class DataclassTests(unittest.TestCase):
    def test_offer_soft_defaults_to_hard(self):
        offer = Offer("doc", 10_000, 500.0, 0.35)
        self.assertEqual(offer.soft_max_bytes, 10_000)
        self.assertEqual(offer.soft_max_latency_ms, 500.0)
        self.assertEqual(offer.soft_quality_floor, 0.35)
        self.assertEqual(offer.max_rounds, 6)

    def test_offer_soft_looser_than_hard_is_clamped(self):
        offer = Offer(
            "doc", 10_000, 500.0, 0.35,
            soft_max_bytes=999_999,
            soft_max_latency_ms=999_999.0,
            soft_quality_floor=0.0,
        )
        self.assertEqual(offer.soft_max_bytes, 10_000)
        self.assertEqual(offer.soft_max_latency_ms, 500.0)
        self.assertEqual(offer.soft_quality_floor, 0.35)

    def test_to_dict_is_json_serialisable(self):
        resource = make_resource()
        offer = Offer("doc", 200_000, 5_000.0, 0.9)
        policy = ServerPolicy()
        result = negotiate(resource, offer, policy)
        for obj in (resource, offer, policy, result, result.transcript and result):
            json.dumps(obj.to_dict())
        no_deal = negotiate(resource, Offer("doc", 10, 10.0, 0.99), policy)
        json.dumps(no_deal.to_dict())
        self.assertIsInstance(no_deal.closest, Counter)
        json.dumps(no_deal.closest.to_dict())


class UtilityTests(unittest.TestCase):
    def test_utilities_in_unit_range(self):
        offer = Offer("doc", 100_000, 1_000.0, 0.0)
        for variant in variants(make_resource()):
            self.assertGreaterEqual(client_utility(variant, offer), 0.0)
            self.assertLessEqual(client_utility(variant, offer), 1.0)
            self.assertGreaterEqual(server_utility(variant), 0.0)
            self.assertLessEqual(server_utility(variant), 1.0)

    def test_client_utility_rewards_quality_penalises_cost(self):
        offer = Offer("doc", 1_000_000, 10_000.0, 0.0)
        cheap_low = {"quality": 0.35, "bytes": 1_000, "est_latency_ms": 30.0}
        cheap_high = {"quality": 1.0, "bytes": 1_000, "est_latency_ms": 30.0}
        pricey_high = {"quality": 1.0, "bytes": 900_000, "est_latency_ms": 9_000.0}
        self.assertGreater(
            client_utility(cheap_high, offer), client_utility(cheap_low, offer)
        )
        self.assertGreater(
            client_utility(cheap_high, offer), client_utility(pricey_high, offer)
        )

    def test_server_utility_penalises_bytes_and_scarcity(self):
        small = {"quality": 0.65, "bytes": 1_000, "est_latency_ms": 30.0}
        large = {"quality": 0.65, "bytes": 1_000_000, "est_latency_ms": 30.0}
        self.assertGreater(server_utility(small), server_utility(large))
        scarce = ServerPolicy(bandwidth_kbps=50.0)
        plentiful = ServerPolicy(bandwidth_kbps=10_000.0)
        self.assertGreater(
            server_utility(large, plentiful), server_utility(large, scarce)
        )
        # Higher quality at the same size is worth more to the server.
        better = {"quality": 1.0, "bytes": 1_000, "est_latency_ms": 30.0}
        self.assertGreater(server_utility(better), server_utility(small))

    def test_fairness_range_and_balance(self):
        self.assertEqual(fairness(0.5, 0.5), 1.0)
        self.assertEqual(fairness(1.0, 0.0), 0.0)
        self.assertTrue(0.0 <= fairness(0.8, 0.3) <= 1.0)
        self.assertGreater(fairness(0.6, 0.5), fairness(0.9, 0.2))


class NegotiationTests(unittest.TestCase):
    def test_convergence_when_feasible(self):
        result = negotiate(make_resource(), Offer("doc", 200_000, 5_000.0, 0.9))
        self.assertIsInstance(result, Agreement)
        self.assertEqual(result.representation, "full")
        self.assertEqual(result.rounds, 1)
        self.assertTrue(0.0 <= result.fairness <= 1.0)

    def test_degradation_instead_of_error(self):
        resource = make_resource()  # full 100k, lite 35k, text 8k, deferred 1k
        cases = [
            (40_000, 0.5, "lite"),
            (10_000, 0.3, "text"),
            (2_000, 0.1, "deferred"),
        ]
        for max_bytes, floor, expected in cases:
            with self.subTest(expected=expected):
                result = negotiate(
                    resource, Offer("doc", max_bytes, 5_000.0, floor)
                )
                self.assertIsInstance(result, Agreement)
                self.assertEqual(result.representation, expected)
                self.assertLessEqual(result.bytes, max_bytes)
                self.assertGreaterEqual(result.quality, floor)

    def test_latency_budget_degrades_too(self):
        # Default policy: full est 820 ms, lite 300 ms, text 84 ms.
        result = negotiate(make_resource(), Offer("doc", 10_000_000, 100.0, 0.3))
        self.assertIsInstance(result, Agreement)
        self.assertEqual(result.representation, "text")
        self.assertLessEqual(result.est_latency_ms, 100.0)

    def test_no_deal_path_names_binding_constraints(self):
        result = negotiate(make_resource(), Offer("doc", 500, 5_000.0, 0.5))
        self.assertIsInstance(result, NoDeal)
        self.assertIn("max_bytes", result.reason)
        self.assertIsNotNone(result.closest)
        # full and lite each violate only max_bytes; closest is the
        # highest-quality of those (fewest violations, then quality).
        self.assertEqual(result.closest.representation, "full")
        self.assertEqual(result.transcript[-1]["type"], "no_deal")

    def test_no_deal_quality_floor(self):
        result = negotiate(make_resource(), Offer("doc", 2_000, 5_000.0, 0.9))
        self.assertIsInstance(result, NoDeal)
        self.assertTrue(
            "max_bytes" in result.reason or "quality_floor" in result.reason
        )
        self.assertIsNotNone(result.closest)

    def test_concession_path_soft_infeasible_hard_feasible(self):
        offer = Offer(
            "doc", 100_000, 5_000.0, 0.35,
            soft_max_bytes=1_000,
            soft_max_latency_ms=100.0,
            soft_quality_floor=0.9,
        )
        result = negotiate(make_resource(), offer)
        self.assertIsInstance(result, Agreement)
        concessions = [e for e in result.transcript if e["type"] == "concede"]
        self.assertTrue(concessions)
        # Concession order: bytes, then latency, then quality floor.
        self.assertEqual(
            [c["dimension"] for c in concessions[:3]],
            ["max_bytes", "max_latency_ms", "quality_floor"],
        )
        # Concessions never pass the hard limits.
        for event in result.transcript:
            if event["type"] in ("offer", "concede"):
                self.assertLessEqual(event["max_bytes"], offer.max_bytes)
                self.assertLessEqual(
                    event["max_latency_ms"], offer.max_latency_ms
                )
                self.assertGreaterEqual(
                    event["quality_floor"], offer.quality_floor
                )
        self.assertLessEqual(result.bytes, offer.max_bytes)
        self.assertLessEqual(result.est_latency_ms, offer.max_latency_ms)
        self.assertGreaterEqual(result.quality, offer.quality_floor)

    def test_concession_reaches_exact_hard_boundary(self):
        # Only lite fits, exactly at every hard limit, and soft is far away:
        # halfway concessions plus the final-round concession must still
        # land the deal within max_rounds.
        offer = Offer(
            "doc", 35_000, 300.0, 0.65,
            soft_max_bytes=10,
            soft_max_latency_ms=21.0,
            soft_quality_floor=1.0,
        )
        result = negotiate(make_resource(), offer)
        self.assertIsInstance(result, Agreement)
        self.assertEqual(result.representation, "lite")
        self.assertLessEqual(result.rounds, offer.max_rounds)

    def test_max_rounds_respected(self):
        offer = Offer(
            "doc", 100_000, 5_000.0, 0.35,
            soft_max_bytes=1_000,
            soft_max_latency_ms=100.0,
            soft_quality_floor=0.9,
            max_rounds=2,
        )
        result = negotiate(make_resource(), offer)
        self.assertIsInstance(result, Agreement)
        self.assertLessEqual(result.rounds, 2)
        self.assertTrue(
            all(e["round"] <= 2 for e in result.transcript)
        )

    def test_determinism(self):
        resource = make_resource(123_456)
        offer = Offer(
            "doc", 50_000, 400.0, 0.3,
            soft_max_bytes=5_000,
            soft_max_latency_ms=100.0,
            soft_quality_floor=0.9,
        )
        policy = ServerPolicy(bandwidth_kbps=250.0, queue_ms=40.0)
        first = negotiate(resource, offer, policy).to_dict()
        for _ in range(5):
            self.assertEqual(negotiate(resource, offer, policy).to_dict(), first)

    def test_transcript_shape(self):
        offer = Offer(
            "doc", 100_000, 5_000.0, 0.35,
            soft_max_bytes=1_000,
            soft_max_latency_ms=100.0,
            soft_quality_floor=0.9,
        )
        result = negotiate(make_resource(), offer)
        types = [e["type"] for e in result.transcript]
        self.assertEqual(types[0], "offer")
        self.assertEqual(types[-2:], ["counter", "accept"])
        self.assertIn("concede", types)
        for event in result.transcript:
            self.assertIn("round", event)
            self.assertIn("actor", event)
            self.assertIn("type", event)
            self.assertIn(event["actor"], ("client", "server"))
            self.assertIn(
                event["type"],
                ("offer", "counter", "concede", "accept", "no_deal"),
            )
            # Every event carries numbers behind it.
            self.assertTrue(
                any(isinstance(v, (int, float)) for v in event.values())
            )
        counter = result.transcript[-2]
        self.assertEqual(counter["actor"], "server")
        self.assertEqual(counter["representation"], result.representation)
        self.assertAlmostEqual(
            counter["nash_product"],
            round(counter["client_utility"] * counter["server_utility"], 6),
        )
        # Rounds are non-decreasing through the transcript.
        rounds = [e["round"] for e in result.transcript]
        self.assertEqual(rounds, sorted(rounds))

    def test_nash_product_selection(self):
        # The counter must be the feasible variant with the highest Nash
        # product (ties: higher quality, fewer bytes).
        resource = make_resource(2_000_000)
        offer = Offer("doc", 5_000_000, 100_000.0, 0.0)
        policy = ServerPolicy()
        result = negotiate(resource, offer, policy)
        self.assertIsInstance(result, Agreement)
        scored = []
        for variant in variants(resource, policy):
            if (
                variant["bytes"] <= offer.max_bytes
                and variant["est_latency_ms"] <= offer.max_latency_ms
                and variant["quality"] >= offer.quality_floor
            ):
                product = client_utility(variant, offer) * server_utility(
                    variant, policy
                )
                scored.append((round(product, 12), variant["quality"],
                               -variant["bytes"], variant["representation"]))
        self.assertEqual(result.representation, max(scored)[3])

    def test_mismatched_resource_rejected(self):
        with self.assertRaises(ValueError):
            negotiate(make_resource(), Offer("other", 100_000, 1_000.0, 0.0))


class RandomisedBudgetRespectTests(unittest.TestCase):
    def test_randomised_offers_never_break_hard_limits(self):
        rng = random.Random(20261212)
        agreements = 0
        no_deals = 0
        for trial in range(2000):
            resource = Resource(
                id="doc",
                title="Document",
                full_bytes=rng.randint(100, 5_000_000),
            )
            max_bytes = rng.randint(0, 6_000_000)
            max_latency = rng.uniform(0, 20_000)
            quality_floor = rng.choice(
                [0.0, 0.1, 0.15, 0.3, 0.35, 0.5, 0.65, 0.9, 1.0]
            )
            # Random soft limits at least as strict as hard.
            soft_bytes = rng.randint(0, max_bytes) if max_bytes else 0
            soft_latency = rng.uniform(0, max_latency) if max_latency else 0.0
            soft_floor = min(1.0, quality_floor + rng.uniform(0, 0.5))
            offer = Offer(
                "doc", max_bytes, max_latency, quality_floor,
                soft_max_bytes=soft_bytes,
                soft_max_latency_ms=soft_latency,
                soft_quality_floor=soft_floor,
                max_rounds=rng.randint(2, 10),
            )
            policy = ServerPolicy(
                bandwidth_kbps=rng.uniform(10, 10_000),
                rtt_ms=rng.uniform(0, 200),
                queue_ms=rng.uniform(0, 500),
                byte_cost=rng.uniform(0, 3),
                quality_value=rng.uniform(0.5, 2),
            )
            result = negotiate(resource, offer, policy)
            with self.subTest(trial=trial):
                self.assertLessEqual(result.rounds, offer.max_rounds)
                # Feasibility at hard limits, computed independently.
                hard_feasible = [
                    v for v in variants(resource, policy)
                    if v["bytes"] <= max_bytes
                    and v["est_latency_ms"] <= max_latency
                    and v["quality"] >= quality_floor
                ]
                if isinstance(result, Agreement):
                    agreements += 1
                    self.assertLessEqual(result.bytes, max_bytes)
                    self.assertLessEqual(result.est_latency_ms, max_latency)
                    self.assertGreaterEqual(result.quality, quality_floor)
                    self.assertTrue(0.0 <= result.fairness <= 1.0)
                    self.assertTrue(0.0 <= result.client_utility <= 1.0)
                    self.assertTrue(0.0 <= result.server_utility <= 1.0)
                    self.assertEqual(
                        result.bytes,
                        bytes_for(resource, result.representation),
                    )
                else:
                    no_deals += 1
                    self.assertIsInstance(result, NoDeal)
                    # With >= 2 rounds, no-deal only when truly infeasible.
                    self.assertEqual(hard_feasible, [])
                    self.assertTrue(result.reason)
                    self.assertIsNotNone(result.closest)
                # Convergence: feasible at hard + room to concede => deal.
                if hard_feasible:
                    self.assertIsInstance(result, Agreement)
        # The random sweep must actually exercise both outcomes.
        self.assertGreater(agreements, 500)
        self.assertGreater(no_deals, 100)


if __name__ == "__main__":
    unittest.main()
