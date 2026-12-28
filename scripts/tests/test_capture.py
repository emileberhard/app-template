import os
import signal
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from unittest.mock import patch

loader = SourceFileLoader("capture", str(Path(__file__).resolve().parents[2] / "Apple/AppStore/capture"))
capture = module_from_spec(spec_from_loader(loader.name, loader))
loader.exec_module(capture)

SIMULATOR = """#!/bin/bash
echo "$2" >> "$CALLS"
case $2 in
  launch) out=$SIMCTL_CHILD_CAPTURE_DIRECTORY; echo "app log"; eval "$APP" ;;
  io) echo shot > "${@: -1}" ;;
esac
"""


class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.root / "xcrun").write_text(SIMULATOR)
        (self.root / "xcrun").chmod(0o755)
        previous = signal.signal(signal.SIGALRM, capture.expire)
        self.addCleanup(signal.signal, signal.SIGALRM, previous)

    def run_app(self, behavior, timeout=20):
        environment = {"PATH": f"{self.root}:{os.environ['PATH']}", "CALLS": str(self.root / "calls"), "APP": behavior}
        with patch.dict(os.environ, environment):
            return capture.capture("device", "bundle", self.root / "output", ["home"], "dark", timeout)

    def calls(self):
        return (self.root / "calls").read_text().split()

    def test_the_app_gets_the_screenshot_it_signals_for(self):
        self.assertEqual(["home"], self.run_app("""
            printf home > $out/.ready; mv $out/.ready $out/ready
            until [[ -e $out/home.png ]]; do sleep 0.01; done
            echo '["home"]' > $out/manifest.json"""))
        self.assertNotIn("terminate", self.calls())

    def test_a_failed_app_reports_its_log_and_is_terminated(self):
        for behavior, timeout, failure in (("exit 1", 20, "exited before finishing"), ("exit 0", 20, "exited before finishing"),
                                           ("exec sleep 20", 1, "exceeded the 1-second deadline")):
            with self.subTest(behavior=behavior), self.assertRaisesRegex(SystemExit, f"{failure}:\napp log"):
                self.run_app(behavior, timeout)
        self.assertEqual(2, self.calls().count("terminate"))
