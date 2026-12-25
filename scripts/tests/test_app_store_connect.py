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
from unittest.mock import ANY, patch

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
            with self.subTest(state=state), patch.object(asc, "api", return_value={"attributes": {"state": state}}), \
                 patch.object(asc.time, "sleep", side_effect=AssertionError("A ready placement must not wait")):
                asc.wait_for_screenshots(["screenshot"])

    def test_unknown_and_processing_states_wait_until_the_deadline(self):
        for state in ("ASSET_PROCESSING", "PENDING", "UPLOAD_COMPLETE", "PARENT_FUTURE_STATE"):
            with self.subTest(state=state), patch.object(asc, "api", return_value={"attributes": {"state": state}}), \
                 patch.object(asc, "DEADLINE", 1), patch.object(asc.time, "monotonic", return_value=2):
                with self.assertRaisesRegex(SystemExit, f"40 minutes.*screenshot.*{state}"):
                    asc.wait_for_screenshots(["screenshot"])

    def test_pending_placements_are_polled_until_every_screenshot_is_ready(self):
        with patch.object(asc, "api", side_effect=[
            {"attributes": {"state": "ACTIVE"}}, {"attributes": {"state": "PENDING"}},
            {"attributes": {"state": "ACTIVE"}}, {"attributes": {"state": "ACTIVE"}},
        ]), patch.object(asc, "DEADLINE", 1), patch.object(asc.time, "monotonic", return_value=0), \
             patch.object(asc.time, "sleep") as sleep:
            asc.wait_for_screenshots(["ipad", "iphone"])
            sleep.assert_called_once_with(20)

    def test_failed_processing_reports_the_apple_failure(self):
        with patch.object(asc, "api", return_value={"attributes": {"state": "FAILED", "stateDetails": "Invalid image"}}):
            with self.assertRaisesRegex(SystemExit, "Invalid image"):
                asc.wait_for_screenshots(["screenshot"])


def store_api(reads):
    def api(method, path, data=None, **params):
        if method == "GET":
            return reads[path]

    return patch.object(asc, "api", side_effect=api)


def writes(api):
    return [call.args for call in api.call_args_list if call.args[0] != "GET"]


class BuildIdentityTests(unittest.TestCase):
    def test_pending_uploads_count_toward_the_next_global_build(self):
        with patch.object(asc, "api", side_effect=[
            [{"attributes": {"version": "10"}}],
            [{"attributes": {"cfBundleVersion": "12"}}],
        ]):
            self.assertEqual(13, asc.next_build_number("app"))

    def test_a_dotted_pending_upload_sets_the_next_global_build(self):
        with patch.object(asc, "api", side_effect=[
            [{"attributes": {"version": "30"}}],
            [{"attributes": {"cfBundleVersion": "42.9.1"}}],
        ]):
            self.assertEqual(43, asc.next_build_number("app"))

    def test_unrecognized_build_versions_stop_allocation(self):
        for version in ("", "1.2.3.4", "1.beta", "１"):
            with self.subTest(version=version), patch.object(asc, "api", side_effect=[
                [{"attributes": {"version": version}}], [],
            ]):
                with self.assertRaisesRegex(SystemExit, "CFBundleVersion"):
                    asc.next_build_number("app")

    def test_acceptance_filters_the_exact_uploaded_build(self):
        with patch.object(asc, "api", return_value=[]) as api:
            self.assertIsNone(asc.processed_build("app", "1.3.2", "11"))
            self.assertEqual("11", api.call_args.kwargs["filter[version]"])
            self.assertEqual("1.3.2", api.call_args.kwargs["filter[preReleaseVersion.version]"])


class UploadFenceTests(unittest.TestCase):
    def test_a_first_attempt_uploads_beside_an_older_build_of_the_same_version(self):
        with patch.object(asc, "uploaded_build_numbers", return_value=["1"]) as existing, \
             patch.object(asc, "next_build_number", return_value=12):
            self.assertEqual((13, False), asc.reserve_build("app", "1.3.2", "13", fenced=False))
            existing.assert_not_called()

    def test_a_first_attempt_takes_a_newer_global_number_than_its_reservation(self):
        with patch.object(asc, "next_build_number", return_value=14), patch.object(asc.time, "sleep") as sleep:
            self.assertEqual((14, False), asc.reserve_build("app", "1.3.2", "13", fenced=False))
            sleep.assert_not_called()

    def test_a_dotted_build_is_reused_with_its_exact_apple_version(self):
        with patch.object(asc, "uploaded_build_numbers", return_value=["9", "12.2", "12.7.2"]), \
             patch.object(asc, "next_build_number") as reserve:
            self.assertEqual(("12.7.2", True), asc.reserve_build("app", "1.3.2", "12", fenced=True))
            reserve.assert_not_called()

    def test_a_fenced_rerun_waits_for_the_build_and_never_reserves_a_second_number(self):
        with patch.object(asc, "uploaded_build_numbers", side_effect=[[], [], ["12"]]), patch.object(asc, "next_build_number") as reserve, \
             patch.object(asc.time, "sleep"):
            self.assertEqual(("12", True), asc.reserve_build("app", "1.3.2", "12", fenced=True))
            reserve.assert_not_called()

    def test_a_retry_never_selects_an_older_build_of_the_same_version(self):
        with patch.object(asc, "uploaded_build_numbers", return_value=["1"]), \
             patch.object(asc.time, "sleep"), patch.object(asc.time, "monotonic", side_effect=[0, 901]):
            with self.assertRaisesRegex(SystemExit, "do not upload again blindly"):
                asc.reserve_build("app", "1.3.2", "12", fenced=True)

    def test_a_fenced_rerun_fails_when_no_build_appears(self):
        with patch.object(asc, "uploaded_build_numbers", return_value=[]), patch.object(asc, "next_build_number") as reserve, \
             patch.object(asc.time, "sleep"), patch.object(asc.time, "monotonic", side_effect=[0, 1, 1000]):
            with self.assertRaisesRegex(SystemExit, "do not upload again"):
                asc.reserve_build("app", "1.3.2", "12", fenced=True)
            reserve.assert_not_called()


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
    def test_versions_in_review_are_left_untouched(self):
        for state, tag, released in (
            ("WAITING_FOR_REVIEW", "1.0.0", True),
            ("IN_REVIEW", "1.0.1", True),
            ("IN_REVIEW", "1.0.1", False),
        ):
            versions = [draft("1.0.0", state)]
            if released:
                versions.append(LIVE)
            with self.subTest(state=state, tag=tag, released=released), store_api({"apps/app/appStoreVersions": versions}) as api:
                self.assertEqual((None, released), asc.draft_version("app", tag))
                self.assertEqual([], writes(api))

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

    def test_a_new_submission_carries_only_the_requested_version(self):
        def api(method, path, data=None, **params):
            if path == "reviewSubmissions" and method == "POST":
                return {"id": "new"}
            if path == "reviewSubmissions" and params["filter[state]"] == "READY_FOR_REVIEW":
                return drafts
            if path == "reviewSubmissions/event-draft/items":
                return [item("event", "other", "READY_FOR_REVIEW")]
            return []

        for drafts in ([], [{"id": "event-draft"}]):
            with self.subTest(drafts=drafts), patch.object(asc, "api", side_effect=api) as requests:
                asc.submit_for_review("app", "version", "0.14.3")
                self.assertEqual([
                    ("POST", "reviewSubmissions", ANY),
                    ("POST", "reviewSubmissionItems", {"type": "reviewSubmissionItems", "relationships": {
                        "reviewSubmission": {"data": {"type": "reviewSubmissions", "id": "new"}},
                        "appStoreVersion": {"data": {"type": "appStoreVersions", "id": "version"}},
                    }}),
                    ("PATCH", "reviewSubmissions/new", {
                        "type": "reviewSubmissions", "id": "new", "attributes": {"submitted": True},
                    }),
                ], writes(requests))


class UploadCleanupTests(unittest.TestCase):
    def test_a_failed_transfer_reclaims_its_reserved_image(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "display").mkdir()
            (root / "display/01.png").write_bytes(b"fixture image")
            reservation = {"id": "reserved", "attributes": {"uploadOperations": [
                {"url": "https://example.com/upload", "offset": 0, "length": 13, "method": "PUT", "requestHeaders": []}
            ]}}
            with patch.object(asc, "draft_version", return_value=("version", False)), \
                 patch.object(asc, "apply_metadata"), \
                 patch.object(asc, "api", side_effect=[{"id": "library"}, reservation]), \
                 patch.object(asc, "send", side_effect=asc.RequestFailed("transfer failed")), \
                 patch.object(asc, "delete_unplaced") as cleanup:
                with self.assertRaisesRegex(asc.RequestFailed, "transfer failed"):
                    asc.app_store("app", "1.3.2", "11", root / "metadata", root, "notes")
                cleanup.assert_called_once_with(["reserved"])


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
    def test_only_a_newer_unreleased_version_is_accepted(self):
        responses = [[{"attributes": {"versionString": "2.13.0", "appVersionState": "READY_FOR_DISTRIBUTION"}},
                      {"attributes": {"versionString": "2.14.0", "appVersionState": "PREPARE_FOR_SUBMISSION"}}],
                     [{"attributes": {"version": "2.13.1"}}]]
        for version, refusal in (("2.13.0", "already released"), ("2.12.9", "must exceed.*2.13.1"),
                                 ("2.13.1", None), ("2.13.2", None)):
            with self.subTest(version=version), patch.object(asc, "api", side_effect=list(responses)) as api:
                if refusal:
                    with self.assertRaisesRegex(SystemExit, refusal):
                        asc.check_version("app", version)
                else:
                    asc.check_version("app", version)
                self.assertEqual(["apps/app/appStoreVersions", "preReleaseVersions"], [call.args[1] for call in api.call_args_list])
                self.assertEqual("app", api.call_args_list[1].kwargs["filter[app]"])


class TestFlightPolicyTests(unittest.TestCase):
    def test_what_to_test_never_adds_external_groups(self):
        calls = []

        def api(method, path, data=None, **params):
            calls.append((method, path))
            if path == "builds":
                return [{"id": "build", "attributes": {"processingState": "VALID"}}]
            if path == "builds/build/betaBuildLocalizations":
                return [{"id": "notes"}]

        with patch.object(asc, "api", side_effect=api):
            asc.what_to_test("app", "1.3.2", "11", "- Fixed it.")
        self.assertEqual([("PATCH", "betaBuildLocalizations/notes")], [call for call in calls if call[0] != "GET"])
        self.assertNotIn("betaGroups", " ".join(path for _, path in calls))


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
             patch.object(asc, "token", side_effect=["first", "second", "refreshed"]):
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

    def test_persistent_authentication_failure_stops_after_one_refresh(self):
        result, requests = self.run_requests("GET", [401, 401, {"data": []}])
        self.assertIsInstance(result, asc.RequestFailed)
        self.assertIn("401", str(result))
        self.assertIn("invalid token", str(result))
        self.assertEqual(2, len(requests))

    def test_writes_and_forbidden_reads_are_not_retried(self):
        for method, status in (("POST", 401), ("PATCH", 401), ("DELETE", 401), ("PUT", 401), ("GET", 403)):
            with self.subTest(method=method, status=status):
                result, requests = self.run_requests(method, [status, {"data": []}])
                self.assertIsInstance(result, asc.RequestFailed)
                self.assertIn(str(status), str(result))
                self.assertEqual(1, len(requests))

    def test_unsigned_and_other_origin_requests_never_receive_an_apple_token(self):
        for url, headers in ((asc.API + "apps", {}), ("https://example.com/upload", {"Authorization": "Bearer upload"})):
            error = urllib.error.HTTPError(url, 401, "rejected", HTTPMessage(), io.BytesIO(b"invalid"))
            with self.subTest(url=url), \
                 patch.object(asc.urllib.request, "urlopen", side_effect=error) as opener, \
                 patch.object(asc, "token", side_effect=AssertionError("Do not sign upload requests")):
                with self.assertRaisesRegex(asc.RequestFailed, "401"):
                    asc.send(urllib.request.Request(url, headers=headers))
                self.assertEqual(1, opener.call_count)
