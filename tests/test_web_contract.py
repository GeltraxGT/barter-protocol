"""Web/spec/benchmark contract tests (Slice C).

These must pass before Slice A (barter.core) lands: the benchmark
module imports the core lazily, so importing it here must not fail.
"""

import importlib.util
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"


def load_benchmark():
    spec = importlib.util.spec_from_file_location(
        "barter_benchmark", ROOT / "bench" / "benchmark.py")
    module = importlib.util.module_from_spec(spec)
    # Register before exec: dataclasses resolve their module namespace.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class WebFilesTest(unittest.TestCase):
    def test_web_files_exist(self):
        for name in ("index.html", "barter.css", "barter.js"):
            self.assertTrue((WEB / name).is_file(), f"web/{name} missing")

    def test_no_external_urls(self):
        for name in ("index.html", "barter.css", "barter.js"):
            text = (WEB / name).read_text(encoding="utf-8")
            self.assertNotIn("http://", text, name)
            self.assertNotIn("https://", text, name)
            self.assertNotIn("//cdn", text, name)
            self.assertIsNone(
                re.search(r"""(?:src|href)\s*=\s*["']//""", text),
                f"protocol-relative external reference in {name}")

    def test_required_ids_and_labels(self):
        html = (WEB / "index.html").read_text(encoding="utf-8")
        for element_id in (
            "loading-state", "app", "run-negotiation",
            "resource-size", "max-bytes", "bandwidth",
            "max-latency", "quality-floor",
            "client-panel", "server-panel",
            "outcome-banner", "transcript-list",
            "benchmark-table", "benchmark-status",
        ):
            self.assertIn(f'id="{element_id}"', html, element_id)
        for label in (
            "Run negotiation", "Max bytes", "Bandwidth",
            "Quality floor", "Resource size", "Client", "Server",
            "Transcript", "Benchmark",
        ):
            self.assertIn(label, html, label)
        # Sliders are labelled for keyboard/screen-reader users.
        for slider in ("resource-size", "max-bytes", "bandwidth",
                       "max-latency", "quality-floor"):
            self.assertIn(f'for="{slider}"', html, slider)

    def test_loading_state_and_simulation_label(self):
        html = (WEB / "index.html").read_text(encoding="utf-8")
        self.assertIn("Loading the negotiation demo", html)
        self.assertIn("simulation", html.lower())
        js = (WEB / "barter.js").read_text(encoding="utf-8")
        self.assertIn("prefers-reduced-motion", js)
        self.assertIn("../bench/results.json", js)
        # Labelled fallback, not invented numbers, if results missing.
        self.assertIn("not available yet", js)
        css = (WEB / "barter.css").read_text(encoding="utf-8")
        self.assertIn("prefers-reduced-motion", css)
        self.assertIn(":focus-visible", css)

    def test_js_mirrors_ladder(self):
        js = (WEB / "barter.js").read_text(encoding="utf-8")
        for name in ("full", "lite", "text", "deferred"):
            self.assertIn(name, js)
        for token in ("0.65", "0.35", "0.15", "concede", "no_deal"):
            self.assertIn(token, js)


class SpecTest(unittest.TestCase):
    def test_spec_exists_with_key_sections(self):
        spec_path = ROOT / "SPEC.md"
        self.assertTrue(spec_path.is_file(), "SPEC.md missing")
        text = spec_path.read_text(encoding="utf-8")
        for section in (
            "Abstract", "Terminology", "Representation ladder",
            "Message formats", "Negotiation algorithm",
            "Utility functions", "Fairness", "Budget-respect invariant",
            "Security considerations", "Honest limits",
        ):
            self.assertIn(section, text, section)
        self.assertIn("not an IETF document", text)
        for message in ("offer", "counter", "concede", "accept", "no-deal"):
            self.assertIn(message, text.lower(), message)
        for threat in ("Budget lying", "Resource exhaustion",
                       "Deferred-fetch abuse"):
            self.assertIn(threat, text, threat)


class BenchmarkModuleTest(unittest.TestCase):
    def test_benchmark_importable_without_core(self):
        bench = load_benchmark()
        for fn in ("generate_requests", "run_benchmark", "run_fixed",
                   "run_barter", "is_success", "format_table", "main"):
            self.assertTrue(callable(getattr(bench, fn)), fn)

    def test_workload_is_deterministic(self):
        bench = load_benchmark()
        first = bench.generate_requests(seed=7, count=50)
        second = bench.generate_requests(seed=7, count=50)
        self.assertEqual(first, second)
        other = bench.generate_requests(seed=8, count=50)
        self.assertNotEqual(first, other)

    def test_success_definition_is_shared_and_strict(self):
        bench = load_benchmark()
        req = bench.SimRequest(
            index=0, full_bytes=100_000, max_bytes=50_000,
            max_latency_ms=1000.0, quality_floor=0.5,
            bandwidth_kbps=1000.0, rtt_ms=20.0, queue_ms=0.0)
        self.assertTrue(bench.is_success(50_000, 1000.0, 0.5, req))
        self.assertFalse(bench.is_success(50_001, 1000.0, 0.5, req))
        self.assertFalse(bench.is_success(50_000, 1000.1, 0.5, req))
        self.assertFalse(bench.is_success(50_000, 1000.0, 0.49, req))

    def test_fixed_contenders_metrics_shape(self):
        bench = load_benchmark()
        requests = bench.generate_requests(seed=3, count=100)
        for representation in ("full", "lite"):
            metrics = bench.run_fixed(requests, representation)
            self.assertEqual(metrics["requests"], 100)
            self.assertGreaterEqual(metrics["success_rate"], 0.0)
            self.assertLessEqual(metrics["success_rate"], 1.0)
            self.assertEqual(metrics["mean_rounds"], 0.0)


if __name__ == "__main__":
    unittest.main()
