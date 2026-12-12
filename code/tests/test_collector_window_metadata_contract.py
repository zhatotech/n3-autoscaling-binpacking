import importlib.util
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).parents[1]
COLLECTOR = ROOT / "collector"
sys.path.insert(0, str(COLLECTOR))


def _install_locust_stub():
    """locust is not installed in the test env; stub the small surface locustfile uses."""
    if "locust" in sys.modules:
        return
    locust = types.ModuleType("locust")

    class _Event:
        def add_listener(self, fn):
            return fn

    class _Holder:
        def __getattr__(self, name):
            return _Event()

    locust.events = _Holder()
    locust.FastHttpUser = type("FastHttpUser", (), {})
    locust.TaskSet = type("TaskSet", (), {})
    locust.LoadTestShape = type("LoadTestShape", (), {})
    locust.between = lambda a, b: (a, b)
    sys.modules["locust"] = locust


class CollectorWindowMetadataContractTests(unittest.TestCase):
    def setUp(self):
        _install_locust_stub()
        spec = importlib.util.spec_from_file_location(
            "collector_locustfile", COLLECTOR / "locustfile.py")
        self.module = importlib.util.module_from_spec(spec)
        with patch.dict("os.environ", {
            "RUN_ID": "run-1", "SEED": "7", "TELEMETRY_WINDOW_SECONDS": "10",
        }):
            spec.loader.exec_module(self.module)
        self.tmp = tempfile.TemporaryDirectory()
        self.snapshot_path = Path(self.tmp.name) / "snapshot.json"
        self.module.TELEMETRY_PATH = self.snapshot_path
        self.module.window_latencies = [100.0, 200.0, 300.0]
        self.module.window_started = 0.0
        self.module.window_index = 0
        self.module.publish_attempts = 0
        self.module.publish_failures = 0

    def tearDown(self):
        self.tmp.cleanup()

    def test_publish_window_emits_explicit_metadata_to_snapshot_and_controller(self):
        captured = {}

        class Response:
            status = 200
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        def urlopen(request, timeout):
            captured["payload"] = json.loads(request.data)
            return Response()

        with patch.object(self.module.urllib.request, "urlopen", side_effect=urlopen):
            self.module._publish_window(10.5)

        on_disk = json.loads(self.snapshot_path.read_text())
        for record in (on_disk, captured["payload"]):
            self.assertEqual(record["window_id"], "run-1-w00001")
            self.assertEqual(record["window_requests"], 3)
            self.assertEqual(record["window_duration_s"], 10.5)
            self.assertAlmostEqual(record["rps"], 3 / 10.5)

    def test_final_window_static_contract_remains_complete_only(self):
        source = (COLLECTOR / "locustfile.py").read_text()
        final = source[source.index("def _flush_final_window"):source.index("@events.request")]
        self.assertIn("if not window_latencies", final)
        self.assertNotIn("final=True", final)
        self.assertNotIn("window_started =", final)
        self.assertNotIn("TELEMETRY_WINDOW_SECONDS", final)


if __name__ == "__main__":
    unittest.main()
