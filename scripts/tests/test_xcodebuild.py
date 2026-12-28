import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "xcodebuild"
PROJECT = next((SCRIPT.parents[1] / "Apple").glob("*.xcodeproj")).name
STUB = """#!/bin/bash
[[ $1 == -resolvePackageDependencies ]] && echo resolve >> "$CALLS" || echo build >> "$CALLS"
exit "${STUB_EXIT:-0}"
"""


class LockedPackageTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for directory in ("bin", "scripts", "derived"):
            (self.root / directory).mkdir()
        shutil.copy(SCRIPT, self.root / "scripts")
        stub = self.root / "bin/xcodebuild"
        stub.write_text(STUB)
        stub.chmod(0o755)
        self.lock = self.root / "Apple" / PROJECT / "project.xcworkspace/xcshareddata/swiftpm/Package.resolved"
        self.lock.parent.mkdir(parents=True)

    def calls(self, stub_exit=0):
        calls = self.root / "calls"
        calls.write_text("")
        environment = {"PATH": f"{self.root / 'bin'}:/usr/bin:/bin", "CALLS": str(calls), "STUB_EXIT": str(stub_exit)}
        subprocess.run([self.root / "scripts/xcodebuild", self.root / "derived", "build"], env=environment, check=False)
        return calls.read_text().split()

    def test_a_project_without_a_lock_only_builds(self):
        self.assertEqual(["build"], self.calls())

    def test_packages_are_fetched_again_only_when_the_lock_changes(self):
        self.lock.write_text("one")
        self.assertEqual(["resolve", "build"], self.calls())
        self.assertEqual(["build"], self.calls())
        self.lock.write_text("two")
        self.assertEqual(["resolve", "build"], self.calls())

    def test_a_failed_fetch_stops_the_build_and_is_tried_again(self):
        self.lock.write_text("one")
        self.assertEqual(["resolve"], self.calls(stub_exit=1))
        self.assertEqual(["resolve", "build"], self.calls())
