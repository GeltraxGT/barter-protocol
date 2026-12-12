"""HTTP layer tests (Slice B): negotiate + fetch round trip over a real
ephemeral-port server.  Requires barter.core (Slice A) per CONTRACT.md.
"""

import json
import threading
import unittest
import urllib.error
import urllib.request

from barter.client import BarterNoDeal, fetch
from barter.core import Resource
from barter.server import make_server


class HttpTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        resources = [
            Resource(id="article", title="Article", full_bytes=100_000),
            Resource(id="note", title="Note", full_bytes=8_000),
        ]
        cls.server = make_server("127.0.0.1", 0, resources=resources)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def test_health(self):
        with urllib.request.urlopen(f"{self.base}/health", timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(json.loads(resp.read()), {"ok": True})

    def test_negotiate_fetch_round_trip(self):
        # Quality floor 0.9 leaves only "full" feasible.
        result = fetch(self.base, "article", max_bytes=200_000,
                       max_latency_ms=60_000, quality_floor=0.9)
        agreement = result["agreement"]
        self.assertEqual(agreement["representation"], "full")
        self.assertEqual(result["representation"], "full")
        self.assertEqual(result["actual_bytes"], agreement["bytes"])
        self.assertEqual(len(result["payload"]), agreement["bytes"])
        self.assertLessEqual(agreement["bytes"], 200_000)

    def test_tight_budget_degrades_instead_of_erroring(self):
        # full=100000, lite=35000, text=8000, deferred=1000 (quality 0.15).
        # A 9000-byte budget with a 0.3 floor leaves only "text" feasible.
        result = fetch(self.base, "article", max_bytes=9_000,
                       max_latency_ms=60_000, quality_floor=0.3)
        self.assertEqual(result["representation"], "text")
        self.assertLessEqual(result["actual_bytes"], 9_000)
        self.assertEqual(result["actual_bytes"], result["agreement"]["bytes"])
        self.assertGreaterEqual(result["agreement"]["quality"], 0.3)

    def test_no_deal_raises_barter_no_deal(self):
        # Nothing fits 100 bytes at quality >= 0.9.
        with self.assertRaises(BarterNoDeal) as ctx:
            fetch(self.base, "article", max_bytes=100,
                  max_latency_ms=60_000, quality_floor=0.9)
        no_deal = ctx.exception.no_deal
        self.assertEqual(no_deal["resource_id"], "article")
        self.assertTrue(no_deal["reason"])

    def test_unknown_resource_404(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(f"{self.base}/resource/nope?repr=full", timeout=5)
        self.assertEqual(ctx.exception.code, 404)

    def test_unknown_representation_404(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(
                f"{self.base}/resource/article?repr=hologram", timeout=5)
        self.assertEqual(ctx.exception.code, 404)

    def test_resource_headers_and_determinism(self):
        url = f"{self.base}/resource/article?repr=lite"
        with urllib.request.urlopen(url, timeout=5) as resp:
            first = resp.read()
            self.assertEqual(resp.headers["X-Barter-Representation"], "lite")
            self.assertEqual(resp.headers["X-Barter-Quality"], "0.65")
        with urllib.request.urlopen(url, timeout=5) as resp:
            self.assertEqual(resp.read(), first)
        self.assertEqual(len(first), 35_000)  # ceil(100000 * 0.35)

    def test_malformed_negotiate_400(self):
        request = urllib.request.Request(
            f"{self.base}/negotiate", data=b"not json",
            headers={"Content-Type": "application/json"}, method="POST")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(request, timeout=5)
        self.assertEqual(ctx.exception.code, 400)

    def test_dict_resources_accepted(self):
        server = make_server(
            "127.0.0.1", 0,
            resources={"note": Resource(id="note", title="Note", full_bytes=8_000)})
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{server.server_address[1]}"
            result = fetch(base, "note", max_bytes=100_000,
                           max_latency_ms=60_000, quality_floor=0.9)
            self.assertEqual(result["actual_bytes"], result["agreement"]["bytes"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
