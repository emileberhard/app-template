import io
import json
import tempfile
import unittest
import urllib.error
import urllib.request
from http.client import HTTPMessage
from importlib.machinery import ModuleSpec, SourceFileLoader
from importlib.util import module_from_spec
from pathlib import Path
from unittest.mock import patch

loader = SourceFileLoader("app_store_connect", str(Path(__file__).resolve().parents[1] / "app-store-connect"))
asc = module_from_spec(ModuleSpec(loader.name, loader))
loader.exec_module(asc)


def setUpModule():
    for stub in (
        patch("sys.stderr", new_callable=io.StringIO),
        patch.object(asc.time, "sleep", side_effect=AssertionError("Unexpected wait")),
    ):
        stub.start()
        unittest.addModuleCleanup(stub.stop)


class ScreenshotProcessingTests(unittest.TestCase):
    def test_ready_placements_need_no_further_processing(self):
        for state in ("ACTIVE", "PARENT_PREPARE_FOR_SUBMISSION", "PARENT_READY_FOR_REVIEW",
                      "PARENT_WAITING_FOR_REVIEW", "PARENT_IN_REVIEW", "PARENT_APPROVED"):
            with self.subTest(state=state), patch.object(asc, "api", return_value={"attributes": {"state": state}}):
                asc.wait_for_screenshots(["screenshot"])

    def test_timeout_identifies_the_placement_and_its_last_state(self):
        for state in ("ASSET_PROCESSING", "PENDING", "UPLOAD_COMPLETE", "PARENT_FUTURE_STATE"):
            responses = [{"attributes": {"state": name}} for name in ("PENDING", state)]
            with self.subTest(state=state), patch.object(asc, "api", side_effect=responses), \
                 patch.object(asc.time, "monotonic", side_effect=[0, asc.DEADLINE + 1]), patch.object(asc.time, "sleep"), \
                 self.assertRaisesRegex(SystemExit, f"phone-1.*{state}"):
                asc.wait_for_screenshots(["phone-1"])

    def test_failed_processing_reports_the_apple_failure(self):
        failed = {"state": "FAILED", "stateDetails": [{"description": "Invalid image"}]}
        with patch.object(asc, "api", return_value={"attributes": failed}), \
             self.assertRaisesRegex(SystemExit, "Invalid image"):
            asc.wait_for_screenshots(["screenshot"])


def store_api(reads):
    def api(method, path, data=None, **params):
        if method == "GET":
            return reads[path]

    return patch.object(asc, "api", side_effect=api)


def writes(api):
    return [call.args for call in api.call_args_list if call.args[0] != "GET"]


def build(number):
    return {"attributes": {"version": number, "uploadedDate": "2026-10-27T08:42:20-07:00"}}


class BuildIdentityTests(unittest.TestCase):
    def test_unrecognized_build_versions_stop_allocation(self):
        for version in ("", "1.2.3.4", "1.beta", "１"):
            with self.subTest(version=version), store_api({"builds": [build(version)], "apps/app/buildUploads": []}), \
                 self.assertRaisesRegex(SystemExit, "CFBundleVersion"):
                asc.next_build_number("app")

    def test_retry_stops_after_fifteen_minutes_without_a_build_of_its_own(self):
        for builds in ([], [build("11")]):
            with self.subTest(builds=builds), store_api({"builds": builds, "apps/app/buildUploads": []}), \
                 patch.object(asc.time, "monotonic", side_effect=[0, 900]), patch.object(asc.time, "sleep"), \
                 self.assertRaisesRegex(SystemExit, "15 minutes"):
                asc.select_build("app", "1.3.2", "2026-10-27T15:42:21Z")


def submission(identifier, version, state):
    return {"id": identifier, "attributes": {"state": state},
            "relationships": {"appStoreVersionForReview": {"data": version and {"type": "appStoreVersions", "id": version}}}}


def item(identifier, version, state):
    return {"id": identifier, "attributes": {"state": state},
            "relationships": {"appStoreVersion": {"data": {"type": "appStoreVersions", "id": version}}}}


LIVE = {"id": "live", "attributes": {"appVersionState": "READY_FOR_DISTRIBUTION", "versionString": "0.9.0"}}


def draft(version, state):
    return {"id": "draft", "attributes": {"versionString": version, "appVersionState": state}}


class ReviewPolicyTests(unittest.TestCase):
    def test_a_new_tag_only_removes_its_own_item_before_updating_the_draft(self):
        removed = {"type": "reviewSubmissionItems", "id": "ours", "attributes": {"removed": True}}
        update = {"versionString": "1.1.0", "releaseType": "MANUAL"}

        def api(method, path, data=None, **params):
            if method == "PATCH" and path == "appStoreVersions/draft":
                self.assertEqual([], list(states))
                return {"attributes": update}
            if method != "GET":
                return
            if path == "appStoreVersions/draft":
                return {"attributes": {"appVersionState": next(states)}}
            return reads[path]

        for state, version_states, expected in (
            ("READY_FOR_REVIEW", ["PREPARE_FOR_SUBMISSION"], [("DELETE", "reviewSubmissionItems/ours")]),
            ("UNRESOLVED_ISSUES", ["DEVELOPER_REJECTED"], [("PATCH", "reviewSubmissionItems/ours", removed)]),
            ("CANCELING", ["IN_REVIEW", "DEVELOPER_REJECTED"], []),
        ):
            states = iter(version_states)
            reads = {
                "apps/app/appStoreVersions": [draft("1.0.0", "READY_FOR_REVIEW"), LIVE],
                "reviewSubmissions": [submission("review", "draft", state)],
                "reviewSubmissions/review/items": [item("other", "event", "READY_FOR_REVIEW"), item("ours", "draft", "READY_FOR_REVIEW")],
            }
            with self.subTest(state=state), patch.object(asc, "api", side_effect=api) as requests, patch.object(asc.time, "sleep"):
                self.assertEqual(("draft", True), asc.draft_version("app", "1.1.0"))
                self.assertEqual(expected + [("PATCH", "appStoreVersions/draft", {
                    "type": "appStoreVersions", "id": "draft", "attributes": update,
                })], writes(requests))

    def test_a_rejected_version_resolves_its_own_item_in_its_own_submission(self):
        with store_api({
            "reviewSubmissions": [submission("event", None, "UNRESOLVED_ISSUES"), submission("rejected", "version", "UNRESOLVED_ISSUES")],
            "reviewSubmissions/rejected/items": [item("other", "event-version", "REJECTED"), item("ours", "version", "REJECTED")],
        }) as api:
            asc.submit_for_review("app", "version", "0.14.3")
        self.assertEqual([
            ("PATCH", "reviewSubmissionItems/ours", {"type": "reviewSubmissionItems", "id": "ours", "attributes": {"resolved": True}}),
            ("PATCH", "reviewSubmissions/rejected", {"type": "reviewSubmissions", "id": "rejected", "attributes": {"submitted": True}}),
        ], writes(api))

    def test_a_rerun_resumes_its_own_submission_instead_of_withdrawing_it(self):
        with store_api({
            "apps/app/appStoreVersions": [draft("0.14.3", "READY_FOR_REVIEW"), LIVE],
            "reviewSubmissions": [submission("resolved", "draft", "UNRESOLVED_ISSUES")],
            "reviewSubmissions/resolved/items": [item("ours", "draft", "READY_FOR_REVIEW")],
        }) as api:
            self.assertEqual((None, True), asc.draft_version("app", "0.14.3"))
        self.assertEqual([("PATCH", "reviewSubmissions/resolved", {
            "type": "reviewSubmissions", "id": "resolved", "attributes": {"submitted": True},
        })], writes(api))

class MetadataTests(unittest.TestCase):
    def test_only_changed_fields_are_sent_to_the_editable_localizations(self):
        reads = {
            "appStoreVersions/version/appStoreVersionLocalizations": [
                {"id": "other", "attributes": {"locale": "fr-FR"}},
                {"id": "text", "attributes": {"locale": "en-US", "description": "same", "keywords": "old"}},
            ],
            "apps/app/appInfos": [{"id": "info", "attributes": {"state": "PREPARE_FOR_SUBMISSION"}}],
            "appInfos/info/appInfoLocalizations": [
                {"id": "details", "attributes": {"locale": "en-US", "name": "Old", "subtitle": None}},
            ],
        }
        with tempfile.TemporaryDirectory() as temporary, store_api(reads) as api:
            locale = Path(temporary) / "en-US"
            locale.mkdir()
            (locale / "description.txt").write_text("same")
            (locale / "keywords.txt").write_text("new")
            (locale / "name.txt").write_text("App\n")
            (locale / "subtitle.txt").write_text("Example")
            (locale / "privacy_url.txt").write_text("https://example.com/privacy\n")
            asc.apply_metadata("app", "version", Path(temporary), None)
        self.assertCountEqual([
            ("PATCH", "appStoreVersionLocalizations/text", {"keywords": "new"}),
            ("PATCH", "appInfoLocalizations/details", {"name": "App", "subtitle": "Example", "privacyPolicyUrl": "https://example.com/privacy"}),
        ], [(method, path, data["attributes"]) for method, path, data in writes(api)])

    def test_released_info_is_left_alone_when_updating_version_text_and_notes(self):
        with tempfile.TemporaryDirectory() as temporary, store_api({
            "appStoreVersions/version/appStoreVersionLocalizations": [
                {"id": "loc", "attributes": {"locale": "en-US", "description": "old", "whatsNew": "old"}},
            ],
            "apps/app/appInfos": [{"id": "info", "attributes": {"state": "READY_FOR_DISTRIBUTION"}}],
        }) as api:
            locale = Path(temporary) / "en-US"
            locale.mkdir()
            (locale / "description.txt").write_text("new")
            (locale / "name.txt").write_text("App")
            asc.apply_metadata("app", "version", Path(temporary), "Fixed it.")
        self.assertEqual([("PATCH", "appStoreVersionLocalizations/loc", {
            "type": "appStoreVersionLocalizations", "id": "loc", "attributes": {"description": "new", "whatsNew": "Fixed it."},
        })], writes(api))


class VersionTests(unittest.TestCase):
    def test_version_must_be_unreleased_and_not_older_than_any_upload(self):
        released = {"attributes": {"versionString": "2.10.0", "appVersionState": "READY_FOR_DISTRIBUTION"}}
        short = {"attributes": {"versionString": "3.0", "appVersionState": "READY_FOR_DISTRIBUTION"}}
        pending = draft("2.11.0", "PREPARE_FOR_SUBMISSION")
        beta = [{"attributes": {"version": "2.10.2"}}]

        def api(method, path, **params):
            if path == "apps/app/appStoreVersions":
                return [released if tag != "3.0.0" else short, pending]
            self.assertEqual("preReleaseVersions", path)
            self.assertEqual("app", params.get("filter[app]"))
            return uploaded

        for tag, uploaded, refusal in (
            ("2.10.0", [], "already released"),
            ("3.0.0", [], "already released"),
            ("2.9.0", [], "2.10.0"),
            ("2.9.9", beta, "2.10.2"),
            ("2.10.1", beta, "2.10.2"),
            ("2.10.2", beta, None),
            ("2.10.3", beta, None),
        ):
            with self.subTest(tag=tag), patch.object(asc, "api", api):
                if refusal:
                    with self.assertRaises(SystemExit) as error:
                        asc.check_version("app", tag)
                    self.assertIn(refusal, str(error.exception))
                else:
                    asc.check_version("app", tag)


class TestFlightPolicyTests(unittest.TestCase):
    def test_what_to_test_waits_for_the_exact_build_and_only_updates_notes(self):
        builds = iter([[], [{"id": "ready", "attributes": {"processingState": "VALID"}}]])

        def api(method, path, data=None, **params):
            if path == "builds":
                self.assertEqual("app", params.get("filter[app]"))
                self.assertEqual("1.3.2", params.get("filter[preReleaseVersion.version]"))
                self.assertEqual("11.2", params.get("filter[version]"))
                return next(builds)
            if path == "apps/app/buildUploads":
                return []
            if method == "GET":
                self.assertEqual("builds/ready/betaBuildLocalizations", path)
                return [{"id": "notes"}]

        with patch.object(asc, "api", side_effect=api) as requests, patch.object(asc.time, "sleep"):
            asc.what_to_test("app", "1.3.2", "11.2", "New feature")
        self.assertEqual([("PATCH", "betaBuildLocalizations/notes", {
            "type": "betaBuildLocalizations", "id": "notes", "attributes": {"whatsNew": "New feature"},
        })], writes(requests))

class AuthenticationTests(unittest.TestCase):
    def run_requests(self, method, outcomes):
        requests = []

        def open_request(request, timeout):
            requests.append((request.full_url, request.get_method(), request.get_header("Authorization")))
            outcome = outcomes.pop(0)
            if isinstance(outcome, int):
                error = urllib.error.HTTPError(request.full_url, outcome, "rejected", HTTPMessage(), io.BytesIO(b"invalid token"))
                self.addCleanup(error.close)
                raise error
            return io.BytesIO(json.dumps(outcome).encode())

        with patch.object(asc.urllib.request, "urlopen", side_effect=open_request), \
             patch.object(asc, "token", side_effect=["first", "second", "refreshed"]), patch.object(asc.time, "sleep"):
            try:
                result = asc.api(method, "apps/app/buildUploads")
            except asc.RequestFailed as error:
                result = error
        return result, requests

    def test_second_page_recovers_with_a_fresh_token_without_replaying_first_page(self):
        next_url = asc.API + "apps/app/buildUploads?cursor=AZA&limit=200"
        result, requests = self.run_requests("GET", [
            {"data": [{"id": "first"}], "links": {"next": next_url}},
            401,
            {"data": [{"id": "second"}]},
        ])
        self.assertEqual([{"id": "first"}, {"id": "second"}], result)
        self.assertEqual([
            (asc.API + "apps/app/buildUploads", "GET", "Bearer first"),
            (next_url, "GET", "Bearer second"),
            (next_url, "GET", "Bearer refreshed"),
        ], requests)

    def test_an_upload_to_another_host_never_carries_the_apple_token(self):
        error = urllib.error.HTTPError("https://example.com/upload", 403, "rejected", HTTPMessage(), io.BytesIO(b"invalid"))
        with patch.object(asc.urllib.request, "urlopen", side_effect=error), \
             patch.object(asc, "token", side_effect=AssertionError("Do not sign upload requests")), \
             self.assertRaisesRegex(asc.RequestFailed, "403"):
            asc.send(urllib.request.Request("https://example.com/upload"))
