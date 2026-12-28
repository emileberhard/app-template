import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "release-tag"
IDENTITY = {f"GIT_{role}_{field}": value for role in ("AUTHOR", "COMMITTER") for field, value in (("NAME", "Test"), ("EMAIL", "test@example.com"))}


class ReleaseTagTests(unittest.TestCase):
    def setUp(self):
        self.repository = self.enterContext(tempfile.TemporaryDirectory())
        self.environment = os.environ | IDENTITY | {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        self.git("init", "--quiet")
        self.commit_on_main()

    def git(self, *arguments):
        subprocess.run(["git", *arguments], cwd=self.repository, env=self.environment, check=True)

    def commit_on_main(self):
        self.git("commit", "--quiet", "--allow-empty", "--message", "Change")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")

    def tag(self, name, message="- Faster."):
        self.git("tag", "--annotate", name, "--message", message)

    def release_tag(self, *arguments):
        return subprocess.run([SCRIPT, *arguments], cwd=self.repository, env=self.environment, capture_output=True, text=True, check=False)

    def assert_refused(self, version, reason):
        result = self.release_tag("admit", version)
        self.assertEqual((1, ""), (result.returncode, result.stdout))
        self.assertIn(reason, result.stderr)

    def test_the_newest_version_on_main_is_admitted_with_its_notes(self):
        self.tag("1.9.0")
        self.commit_on_main()
        self.tag("1.10.0", "- Faster.\n- Smaller.")
        self.tag("2.0.0-beta")
        self.tag("v3.0.0")
        self.commit_on_main()
        result = self.release_tag("admit", "1.10.0")
        self.assertEqual((0, "- Faster.\n- Smaller.\n", ""), (result.returncode, result.stdout, result.stderr))
        self.assertEqual("1.10.0\n", self.release_tag("newest").stdout)

    def test_an_older_version_is_refused(self):
        self.tag("1.9.0")
        self.tag("1.10.0")
        self.assert_refused("1.9.0", "1.10.0 is newer than 1.9.0")

    def test_other_tag_names_are_refused(self):
        for name in ("v1.0.0", "1.0", "01.0.0", "1.0.0-beta"):
            self.tag(name)
            with self.subTest(name=name):
                self.assert_refused(name, "is not MAJOR.MINOR.PATCH")

    def test_a_lightweight_tag_is_refused(self):
        self.git("tag", "1.0.0")
        self.assert_refused("1.0.0", "must be annotated")

    def test_a_commit_outside_main_is_refused(self):
        self.git("commit", "--quiet", "--allow-empty", "--message", "Unmerged")
        self.tag("1.0.0")
        self.assert_refused("1.0.0", "is not on main")

    def test_notes_that_are_not_a_list_are_refused(self):
        for version, message in (("1.0.0", "Release 1.0.0"), ("1.0.1", "Changes:\n- Faster."), ("1.0.2", "")):
            self.tag(version, message)
            with self.subTest(message=message):
                self.assert_refused(version, 'every line starting with "- "')
