import io
import json
import tempfile
import unittest
import urllib.error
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
        patch.object(asc.time, "sleep"),
        patch.object(asc.time, "monotonic", side_effect=AssertionError("Unexpected wait")),
    ):
        stub.start()
        unittest.addModuleCleanup(stub.stop)


class StoreTestCase(unittest.TestCase):
    def store(self, reads):
        def get(path, **params):
            answer = reads[path]
            return next(answer) if hasattr(answer, "__next__") else answer

        self.writes = []

        def write(method, path, data=None):
            self.writes.append((method, path, data))
            return {"id": f"new-{len(self.writes)}", "attributes": {"uploadOperations": []}}

        self.enterContext(patch.object(asc.time, "monotonic", return_value=0))
        self.enterContext(patch.object(asc, "write", write))
        return self.enterContext(patch.object(asc, "get", side_effect=get))

    def changes(self):
        return [(method, path, (data or {}).get("attributes")) for method, path, data in self.writes]


def state(name, **attributes):
    return {"attributes": {"state": name, **attributes}}


class ScreenshotProcessingTests(StoreTestCase):
    def test_only_placed_screenshots_count_as_ready(self):
        for name, ready in (("ACTIVE", True), ("PARENT_PREPARE_FOR_SUBMISSION", True), ("PARENT_IN_REVIEW", True),
                            ("ASSET_PROCESSING", False), ("PENDING", False), ("PARENT_FUTURE_STATE", False)):
            with self.subTest(state=name):
                self.store({"appAssetLibraryPlacements/ipad": state("ACTIVE"), "appAssetLibraryPlacements/iphone": state(name)})
                self.assertEqual(ready, asc.screenshots_ready(["ipad", "iphone"]))

    def test_failed_processing_reports_the_apple_failure(self):
        self.store({"appAssetLibraryPlacements/iphone": state("FAILED", stateDetails=[{"description": "Invalid image"}])})
        with self.assertRaisesRegex(SystemExit, "Invalid image"):
            asc.screenshots_ready(["iphone"])


class RetryTests(StoreTestCase):
    def test_only_an_accepted_upload_of_this_exact_build_counts_as_uploaded(self):
        for states, expected in ((["PROCESSING"], "true"), (["AWAITING_UPLOAD", "COMPLETE"], "true"), (["FAILED"], "false"), (["AWAITING_UPLOAD"], "false"), ([], "false")):
            get = self.store({"apps/app/buildUploads": [{"attributes": {"state": {"state": name}}} for name in states]})
            with self.subTest(states=states), patch("sys.stdout", new_callable=io.StringIO) as output:
                asc.uploaded("app", "1.3.2", "57")
                self.assertEqual(expected, output.getvalue().strip())
                self.assertEqual(("1.3.2", "57"), tuple(get.call_args.kwargs[f"filter[{name}]"] for name in ("cfBundleShortVersionString", "cfBundleVersion")))

    def test_a_rejected_upload_stops_with_apples_reason_unless_a_later_one_was_accepted(self):
        rejected = {"attributes": {"state": {"state": "FAILED", "errors": [{"code": "90626"}]}}}
        self.store({"builds": [], "apps/app/buildUploads": [rejected]})
        with self.assertRaisesRegex(SystemExit, "90626"):
            asc.processed_build("app", "1.3.2", "57")
        self.store({"builds": iter([[], [{"id": "ready", "attributes": {"processingState": "VALID"}}]]),
                    "apps/app/buildUploads": [{"attributes": {"state": {"state": "PROCESSING"}}}, rejected]})
        self.assertEqual("ready", asc.processed_build("app", "1.3.2", "57"))


def submission(identifier, version, name):
    return {"id": identifier, "attributes": {"state": name}, "relationships": {"appStoreVersionForReview": {"data": version and {"id": version}}}}


def item(identifier, version, name):
    return {"id": identifier, "attributes": {"state": name}, "relationships": {"appStoreVersion": {"data": {"id": version}}}}


def draft(version, name):
    return {"id": "draft", "attributes": {"versionString": version, "appVersionState": name}}


class ReviewPolicyTests(StoreTestCase):
    def test_versions_in_review_are_left_untouched(self):
        for name, tag, released in (("WAITING_FOR_REVIEW", "1.0.0", True), ("IN_REVIEW", "1.0.1", True), ("READY_FOR_REVIEW", "1.0.1", False)):
            with self.subTest(state=name, tag=tag, released=released):
                self.store({})
                self.assertIsNone(asc.claim_draft("app", draft("1.0.0", name), tag, released))
                self.assertEqual([], self.writes)

    def test_a_tag_older_than_the_draft_stops(self):
        with self.assertRaisesRegex(SystemExit, "1.10.0 is newer than 1.9.0"):
            asc.claim_draft("app", draft("1.10.0", "PREPARE_FOR_SUBMISSION"), "1.9.0", True)

    def test_a_new_tag_only_removes_its_own_item_before_updating_the_draft(self):
        for name, version_states, expected in (
            ("READY_FOR_REVIEW", ["PREPARE_FOR_SUBMISSION"], [("DELETE", "reviewSubmissionItems/ours", None)]),
            ("UNRESOLVED_ISSUES", ["DEVELOPER_REJECTED"], [("PATCH", "reviewSubmissionItems/ours", {"removed": True})]),
            ("CANCELING", ["IN_REVIEW", "DEVELOPER_REJECTED"], []),
        ):
            states = iter([{"attributes": {"appVersionState": version_state}} for version_state in version_states])
            with self.subTest(state=name):
                self.store({
                    "reviewSubmissions": [submission("review", "draft", name)],
                    "reviewSubmissions/review/items": [item("other", "event", "READY_FOR_REVIEW"), item("ours", "draft", "READY_FOR_REVIEW")],
                    "appStoreVersions/draft": states,
                })
                self.assertEqual("draft", asc.claim_draft("app", draft("1.0.0", "READY_FOR_REVIEW"), "1.1.0", True))
                self.assertEqual([], list(states))
                self.assertEqual(expected + [("PATCH", "appStoreVersions/draft", {"versionString": "1.1.0", "releaseType": "MANUAL"})], self.changes())

    def test_a_rejected_version_resolves_its_own_item_in_its_own_submission(self):
        self.store({
            "reviewSubmissions": [submission("event", None, "UNRESOLVED_ISSUES"), submission("rejected", "version", "UNRESOLVED_ISSUES")],
            "reviewSubmissions/rejected/items": [item("other", "event-version", "REJECTED"), item("ours", "version", "REJECTED")],
        })
        asc.submit_for_review("app", "version", "0.14.3")
        self.assertEqual([
            ("PATCH", "reviewSubmissionItems/ours", {"resolved": True}),
            ("PATCH", "reviewSubmissions/rejected", {"submitted": True}),
        ], self.changes())

    def test_a_rerun_resumes_its_own_submission_instead_of_withdrawing_it(self):
        self.store({
            "reviewSubmissions": [submission("resolved", "draft", "UNRESOLVED_ISSUES")],
            "reviewSubmissions/resolved/items": [item("ours", "draft", "READY_FOR_REVIEW")],
        })
        self.assertIsNone(asc.claim_draft("app", draft("0.14.3", "READY_FOR_REVIEW"), "0.14.3", True))
        self.assertEqual([("PATCH", "reviewSubmissions/resolved", {"submitted": True})], self.changes())

    def test_a_new_submission_carries_only_the_requested_version(self):
        open_submissions = [submission("event-draft", None, "READY_FOR_REVIEW"), submission("empty", None, "READY_FOR_REVIEW")]
        for available, used in ((open_submissions[:1], "new-1"), (open_submissions, "empty")):
            with self.subTest(used=used):
                self.store({
                    "reviewSubmissions": available,
                    "reviewSubmissions/event-draft/items": [item("event", "other", "READY_FOR_REVIEW")],
                    "reviewSubmissions/empty/items": [],
                })
                asc.submit_for_review("app", "version", "0.14.3")
                self.assertEqual([
                    ("POST", "reviewSubmissionItems", {"type": "reviewSubmissionItems", "relationships": {
                        "reviewSubmission": {"data": {"type": "reviewSubmissions", "id": used}},
                        "appStoreVersion": {"data": {"type": "appStoreVersions", "id": "version"}},
                    }}),
                    ("PATCH", f"reviewSubmissions/{used}", {"type": "reviewSubmissions", "id": used, "attributes": {"submitted": True}}),
                ], self.writes[-2:])


class VersionTests(unittest.TestCase):
    def test_version_must_be_unreleased_and_not_older_than_any_upload(self):
        released = {"attributes": {"versionString": "2.10.0", "appVersionState": "READY_FOR_DISTRIBUTION"}}
        short = {"attributes": {"versionString": "3.0", "appVersionState": "READY_FOR_DISTRIBUTION"}}
        pending = draft("2.11.0", "PREPARE_FOR_SUBMISSION")
        beta = [{"attributes": {"version": "2.10.2"}}]

        def get(path, **params):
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
            with self.subTest(tag=tag), patch.object(asc, "get", get):
                if refusal:
                    with self.assertRaises(SystemExit) as error:
                        asc.check_version("app", tag)
                    self.assertIn(refusal, str(error.exception))
                else:
                    asc.check_version("app", tag)


class AppStoreTests(StoreTestCase):
    def test_a_later_version_replaces_the_screenshots_selects_the_build_and_goes_to_review(self):
        self.store({
            "apps/app/appStoreVersions": [draft("1.1.0", "PREPARE_FOR_SUBMISSION"), {"attributes": {"appVersionState": "READY_FOR_DISTRIBUTION"}}],
            "appStoreVersions/draft/appStoreVersionLocalizations": [{"id": "english", "attributes": {"locale": "en-US"}}],
            "apps/app/assetLibrary": {"id": "library"},
            "appStoreVersionLocalizations/english/placements": [{"id": "old", "relationships": {"image": {"data": {"id": "old-image"}}}}],
            "appAssetLibraryImages/old-image": {"relationships": {"placements": {"data": []}}},
            "appAssetLibraryImages/new-3": {"relationships": {"placements": {"data": [{"id": "new-6"}]}}},
            "builds": iter([[], [{"id": "ready", "attributes": {"processingState": "VALID"}}]]),
            "apps/app/buildUploads": [],
            "appAssetLibraryPlacements/new-6": iter([state("PENDING"), state("ACTIVE")]),
            "reviewSubmissions": [],
        })
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "screenshots/PHONE").mkdir(parents=True)
            (root / "screenshots/PHONE/01-home.png").write_bytes(b"image")
            (root / "notes.md").write_text("- Faster.\n")
            asc.app_store("app", "1.1.0", "57", root / "metadata", root / "screenshots", root / "notes.md")
        self.assertEqual([
            ("PATCH", "appStoreVersions/draft", {"releaseType": "MANUAL"}),
            ("PATCH", "appStoreVersionLocalizations/english", {"whatsNew": "- Faster."}),
            ("POST", "appAssetLibraryImages", {"fileName": "01-home.png", "fileSize": 5, "category": "APP_SCREENSHOTS_AND_PREVIEWS"}),
            ("PATCH", "appAssetLibraryImages/new-3", {"uploaded": True}),
            ("DELETE", "appAssetLibraryPlacements/old", None),
            ("POST", "appAssetLibraryPlacements", {"placementType": "APP_SCREENSHOT", "placementGroup": "PHONE"}),
            ("POST", "appAssetLibraryPlacementOrderingRequests", {"placementGroup": "PHONE"}),
            ("DELETE", "appAssetLibraryImages/old-image", None),
            ("PATCH", "appStoreVersions/draft/relationships/build", None),
            ("POST", "reviewSubmissions", {"platform": "IOS"}),
            ("POST", "reviewSubmissionItems", None),
            ("PATCH", "reviewSubmissions/new-10", {"submitted": True}),
        ], self.changes())
        self.assertEqual({"type": "builds", "id": "ready"}, self.writes[8][2])


class MetadataTests(StoreTestCase):
    def test_only_changed_fields_are_sent_to_the_editable_localizations(self):
        self.store({
            "appStoreVersions/version/appStoreVersionLocalizations": [
                {"id": "other", "attributes": {"locale": "fr-FR"}},
                {"id": "text", "attributes": {"locale": "en-US", "description": "same", "keywords": "old"}},
            ],
            "apps/app/appInfos": [{"id": "info", "attributes": {"state": "PREPARE_FOR_SUBMISSION"}}],
            "appInfos/info/appInfoLocalizations": [{"id": "details", "attributes": {"locale": "en-US", "name": "Old", "subtitle": None}}],
        })
        self.apply({"description": "same", "keywords": "new", "name": "App\n", "subtitle": "Example", "privacy_url": "https://example.com/privacy\n"}, None)
        self.assertEqual([
            ("PATCH", "appStoreVersionLocalizations/text", {"keywords": "new"}),
            ("PATCH", "appInfoLocalizations/details", {"name": "App", "subtitle": "Example", "privacyPolicyUrl": "https://example.com/privacy"}),
        ], self.changes())

    def test_released_info_is_left_alone_when_updating_version_text_and_notes(self):
        self.store({
            "appStoreVersions/version/appStoreVersionLocalizations": [
                {"id": "loc", "attributes": {"locale": "en-US", "description": "old", "whatsNew": "old"}}],
            "apps/app/appInfos": [{"id": "info", "attributes": {"state": "READY_FOR_DISTRIBUTION"}}],
        })
        self.apply({"description": "new", "name": "App"}, "Fixed it.")
        self.assertEqual([("PATCH", "appStoreVersionLocalizations/loc", {"description": "new", "whatsNew": "Fixed it."})], self.changes())

    def apply(self, texts, notes):
        with tempfile.TemporaryDirectory() as temporary:
            locale = Path(temporary) / "en-US"
            locale.mkdir()
            for name, text in texts.items():
                (locale / f"{name}.txt").write_text(text)
            asc.apply_metadata("app", "version", Path(temporary), notes)


class TestFlightTests(StoreTestCase):
    def release(self, groups):
        get = self.store({
            "builds": iter([[], [{"id": "ready", "attributes": {"processingState": "VALID"}}]]),
            "apps/app/buildUploads": [],
            "builds/ready/betaBuildLocalizations": [{"id": "notes"}],
            "betaGroups": groups,
            "builds/ready/buildBetaDetail": {"attributes": {"externalBuildState": "READY_FOR_BETA_SUBMISSION"}},
        })
        with tempfile.NamedTemporaryFile("w", suffix=".md") as notes:
            notes.write("New feature")
            notes.flush()
            asc.testflight("app", "1.3.2", "11", notes.name)
        return {call.args[0]: call.kwargs for call in get.call_args_list}

    def test_internal_testers_get_the_exact_build_with_its_notes(self):
        reads = self.release(groups=[])
        self.assertEqual(("app", "1.3.2", "11"), tuple(reads["builds"][f"filter[{name}]"] for name in ("app", "preReleaseVersion.version", "version")))
        self.assertEqual([("PATCH", "betaBuildLocalizations/notes", {"whatsNew": "New feature"})], self.changes())

    def test_external_groups_of_the_releasing_app_get_a_beta_review(self):
        reads = self.release(groups=[{"id": "group"}])
        self.assertEqual({"filter[app]": "app", "filter[isInternalGroup]": "false"}, reads["betaGroups"])
        self.assertEqual([
            ("POST", "builds/ready/relationships/betaGroups", [{"type": "betaGroups", "id": "group"}]),
            ("POST", "betaAppReviewSubmissions", {"type": "betaAppReviewSubmissions", "relationships": {"build": {"data": {"type": "builds", "id": "ready"}}}}),
        ], self.writes[1:])


    def test_a_build_apple_has_just_processed_is_offered_to_its_groups_until_it_is_found(self):
        self.store({})
        gone = asc.RequestFailed("POST", "builds", "with 404", 404)
        with patch.object(asc, "write", side_effect=[gone, None]) as write:
            asc.wait("The build", lambda: asc.add_to_groups("ready", [{"id": "group"}]))
        self.assertEqual(2, write.call_count)


class RequestTests(unittest.TestCase):
    def requests(self, outcomes, call):
        requests = []

        def open_request(request, timeout):
            requests.append((request.get_method(), request.full_url, request.get_header("Authorization")))
            outcome = outcomes.pop(0)
            if isinstance(outcome, int):
                raise urllib.error.HTTPError(request.full_url, outcome, "rejected", HTTPMessage(), io.BytesIO(b"reason"))
            return io.BytesIO(json.dumps(outcome).encode())

        tokens = (f"token-{number}" for number in range(9))
        with patch.object(asc.urllib.request, "urlopen", open_request), patch.object(asc, "token", lambda: next(tokens)):
            try:
                result = call()
            except asc.RequestFailed as failure:
                result = str(failure)
        return result, requests

    def test_a_rejected_page_is_read_again_with_a_fresh_token(self):
        following = asc.API + "apps?cursor=AZA"
        result, requests = self.requests([{"data": ["first"], "links": {"next": following}}, 401, {"data": ["second"]}], lambda: asc.get("apps"))
        self.assertEqual(["first", "second"], result)
        self.assertEqual([("GET", asc.API + "apps", "Bearer token-0"), ("GET", following, "Bearer token-1"), ("GET", following, "Bearer token-2")], requests)

    def test_only_requests_that_are_safe_to_repeat_are_repeated(self):
        for method, path, status, attempts in (
            ("GET", "apps", 401, 6), ("GET", "apps", 403, 1), ("GET", "apps", 500, 6), ("PATCH", "apps", 401, 6), ("DELETE", "apps", 503, 6),
            ("POST", "apps", 401, 6), ("POST", "apps", 500, 1), ("POST", "apps", 429, 6), ("POST", "builds/1/relationships/betaGroups", 500, 6),
        ):
            with self.subTest(method=method, path=path, status=status):
                failure, requests = self.requests([status] * 6, lambda: asc.send(method, asc.API + path))
                self.assertIn(f"{status}: reason", failure)
                self.assertEqual(attempts, len(requests))

    def test_a_deletion_whose_target_is_gone_is_done(self):
        result, _ = self.requests([404], lambda: asc.send("DELETE", asc.API + "apps"))
        self.assertEqual(b"", result)

    def test_upload_requests_never_receive_an_apple_token(self):
        _, requests = self.requests([{}], lambda: asc.send("PUT", "https://example.com/upload", b"image", {}))
        self.assertEqual([("PUT", "https://example.com/upload", None)], requests)
