import io
import subprocess
import tempfile
import unittest
from contextlib import contextmanager
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
loader = SourceFileLoader("capture", str(ROOT / "Apple/AppStore/capture"))
capture = module_from_spec(spec_from_loader(loader.name, loader))
loader.exec_module(capture)


class CaptureFailed(Exception):
    pass


class FailureTests(unittest.TestCase):
    def test_a_failing_cleanup_is_reported_without_replacing_the_capture_failure(self):
        broken = False

        def simctl(command, **options):
            result = subprocess.CompletedProcess(command, int(broken), "light", "Unable to lookup in current state: Shutdown")
            if options.get("check"):
                result.check_returncode()
            return result

        @contextmanager
        def warm_simulator(device):
            yield "simulator"

        with tempfile.TemporaryDirectory() as shared, patch.object(capture, "SHARED_SIMULATORS", Path(shared)), \
             patch.object(capture, "warm_simulator", warm_simulator), patch("sys.stderr", new_callable=io.StringIO) as reported, \
             patch.object(capture.subprocess, "run", simctl):
            for scope, arguments in ((capture.preview_state, ("simulator", "dark")), (capture.kept_simulator, ("phone",)),
                                     (capture.fresh_simulator, ("phone", "runtime"))):
                for captured, reported_failure in ((False, CaptureFailed), (True, subprocess.CalledProcessError)):
                    broken = False
                    with self.subTest(scope=scope.__name__, captured=captured), self.assertRaises(reported_failure), scope(*arguments):
                        broken = True
                        if not captured:
                            raise CaptureFailed
        self.assertEqual(4, reported.getvalue().count("Shutdown"))

    def test_every_workflow_stops_when_a_command_inside_a_pipeline_fails(self):
        for workflow in (ROOT / ".github/workflows").glob("*.yml"):
            with self.subTest(workflow=workflow.name):
                self.assertIn("\ndefaults:\n  run:\n    shell: bash\n", workflow.read_text())


if __name__ == "__main__":
    unittest.main()
