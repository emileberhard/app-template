import subprocess
import unittest
from contextlib import nullcontext
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from unittest.mock import patch

loader = SourceFileLoader("capture", str(Path(__file__).resolve().parents[2] / "Apple/AppStore/capture"))
capture = module_from_spec(spec_from_loader(loader.name, loader))
loader.exec_module(capture)


class KeptSimulatorTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(capture, "warm_simulator", return_value=nullcontext("device")))

    def failed_shutdown(self, command, **options):
        self.assertEqual(command, ["xcrun", "simctl", "shutdown", "device"])
        result = subprocess.CompletedProcess(command, 1)
        if options.get("check"):
            result.check_returncode()
        return result

    def test_failed_shutdown_preserves_capture_diagnostics(self):
        with patch.object(subprocess, "run", self.failed_shutdown):
            with self.assertRaisesRegex(SystemExit, "capture timed out"):
                with capture.kept_simulator("phone"):
                    raise SystemExit("capture timed out")

    def test_failed_shutdown_prevents_caching_after_success(self):
        with patch.object(subprocess, "run", self.failed_shutdown):
            with self.assertRaises(subprocess.CalledProcessError):
                with capture.kept_simulator("phone"):
                    pass
