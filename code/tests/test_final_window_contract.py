"""Static contract tests for terminal telemetry-window handling.

Frozen contract (A1B0 r1): the controller only ever receives COMPLETE windows.
A residual tail shorter than TELEMETRY_WINDOW_SECONDS stays in the raw capture
and is deliberately not published, because the canonical replay
(tools/reconcile_metric.replay_windows) can only reconstruct complete windows.
Fabricating a partial window would make the controller metric unreproducible
and would break the raw->controller reconciliation gate.
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = (ROOT / "collector" / "locustfile.py").read_text()


def _function_body(name):
    start = SOURCE.index(f"def {name}(")
    rest = SOURCE[start:]
    end = rest.index("\n\n\n") if "\n\n\n" in rest else len(rest)
    return rest[:end]


class FinalWindowContractTests(unittest.TestCase):
    def test_test_stop_calls_final_window_handler_before_summary(self):
        stop = _function_body("stop_raw_capture")
        self.assertIn("_flush_final_window", stop)
        self.assertLess(stop.index("_flush_final_window"), stop.index("summary = {"))

    def test_final_flush_guards_on_empty_window(self):
        fn = _function_body("_flush_final_window")
        self.assertIn("if not window_latencies", fn)
        self.assertIn("return", fn)

    def test_final_flush_does_not_fabricate_elapsed_time(self):
        fn = _function_body("_flush_final_window")
        self.assertNotIn("final=True", fn)
        self.assertNotIn("window_started =", fn)
        self.assertNotIn("TELEMETRY_WINDOW_SECONDS", fn)

    def test_publish_window_requires_full_window(self):
        fn = _function_body("_publish_window")
        self.assertIn(
            "if elapsed < TELEMETRY_WINDOW_SECONDS or not window_latencies:", fn)

    def test_summary_contains_quantitative_tail_accounting(self):
        stop = _function_body("stop_raw_capture")
        for field in (
            '"windows_published": window_index',
            '"residual_tail_requests": residual_tail_requests',
            '"residual_tail_seconds": residual_tail_seconds',
            '"total_requests": request_count',
        ):
            self.assertIn(field, stop)

    def test_tail_accounting_uses_real_monotonic_elapsed_time(self):
        stop = _function_body("stop_raw_capture")
        self.assertIn("stop_monotonic = time.monotonic()", stop)
        self.assertIn("len(window_latencies)", stop)
        self.assertIn("stop_monotonic - window_started", stop)
        self.assertIn("else 0.0", stop)
        self.assertLess(stop.index("_flush_final_window(stop_monotonic)"),
                         stop.index("residual_tail_requests ="))

    def test_summary_does_not_fabricate_tail_window(self):
        fn = _function_body("_flush_final_window")
        self.assertNotIn("window_started =", fn)
        stop = _function_body("stop_raw_capture")
        self.assertIn("if window_started is not None else 0", stop)
        self.assertIn("if residual_tail_requests", stop)


if __name__ == "__main__":
    unittest.main()
