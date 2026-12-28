import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "passed-ci"
FAKE_GH = """#!/bin/bash
for argument in "$@"; do
  case $argument in
    repos/*) file="$RESPONSES/$(basename "$argument").json" ;;
    name=*) echo "${argument#name=}" > "$RESPONSES/asked" ;;
  esac
done
jq -r "${@: -1}" "$file"
"""


def artifact(run, expired=False, head_repository=1):
    return {"expired": expired, "workflow_run": {"id": run, "repository_id": 1, "head_repository_id": head_repository}}


class PassedCI(unittest.TestCase):
    def find(self, artifacts, runs):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "gh").write_text(FAKE_GH)
            (root / "gh").chmod(0o755)
            (root / "artifacts.json").write_text(json.dumps({"artifacts": artifacts}))
            for run, (path, conclusion) in runs.items():
                (root / f"{run}.json").write_text(json.dumps({"path": path, "conclusion": conclusion}))
            result = subprocess.run([SCRIPT], check=False, capture_output=True, text=True, cwd=SCRIPT.parent, env={
                "PATH": f"{root}:{os.environ['PATH']}", "RESPONSES": str(root), "GITHUB_REPOSITORY": "owner/app"})
            self.assertEqual(result.returncode, 0, result.stderr)
            tree = subprocess.run(["git", "rev-parse", "HEAD^{tree}"], capture_output=True, text=True, check=True, cwd=SCRIPT.parent).stdout.strip()
            self.assertEqual((root / "asked").read_text().strip(), f"app-store-screenshots-{tree}")
            return result.stdout.strip()

    def test_only_a_green_ci_run_of_this_repository_counts(self):
        ci = ".github/workflows/ci.yml"
        artifacts = [artifact(1, expired=True), artifact(2, head_repository=9), artifact(3), artifact(4), artifact(5), artifact(6)]
        runs = {1: (ci, "success"), 2: (ci, "success"), 3: (ci, "failure"), 4: (".github/workflows/other.yml", "success"),
                5: (ci, None), 6: (ci, "success")}
        self.assertEqual(self.find(artifacts, runs), "6")
        self.assertEqual(self.find(artifacts[:5], runs), "")


if __name__ == "__main__":
    unittest.main()
