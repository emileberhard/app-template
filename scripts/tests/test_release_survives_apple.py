import contextlib
import io
import itertools
import json
import os
import random
import re
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from http.client import HTTPMessage, RemoteDisconnected
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qsl, urlsplit

loader = SourceFileLoader("release_script", str(Path(__file__).resolve().parents[1] / "app-store-connect"))
asc = module_from_spec(spec_from_loader(loader.name, loader))
loader.exec_module(asc)

VERSION = "1.4.0"
DISPLAYS = {"IPAD": 1, "IPHONE": 3}
SUBMITTED = {"WAITING_FOR_REVIEW", "IN_REVIEW"}


class LostAcknowledgement(Exception):
    pass


class AppStore:
    def __init__(self, chance, faults=True, rejection=None):
        self.chance, self.faults, self.rejection = chance, faults, rejection
        self.now, self.ids, self.streak = 0.0, itertools.count(1), {}
        self.apps = chance.sample([("phone", "example.App"), ("tv", "example.AppTV")], 2)
        self.live = chance.random() < 0.7
        self.versions, self.images, self.placements, self.submissions, self.locales = {}, {}, {}, {}, {}
        self.groups, self.beta_reviews, self.touched_apps, self.lost_images = {}, [], set(), set()
        self.builds = [{"id": "stale", "version": VERSION, "number": chance.choice(["7", "7.10.2"]), "at": -9e6, "state": "COMPLETE"},
                       {"id": "failed", "version": "1.3.9", "number": "9", "at": -8e6, "state": "FAILED"}]
        if self.live:
            self.versions["live"] = {"name": "1.3.0", "state": "READY_FOR_DISTRIBUTION", "build": "old", "type": "MANUAL"}
        self.pending = chance.choice([None, "PREPARE_FOR_SUBMISSION", "REJECTED", "READY_FOR_REVIEW", "WAITING_FOR_REVIEW", "PENDING_DEVELOPER_RELEASE"])
        if not self.live and self.pending in {"READY_FOR_REVIEW", "REJECTED", "PENDING_DEVELOPER_RELEASE"}:
            self.pending = "PREPARE_FOR_SUBMISSION"
        if self.pending:
            self.add_version("draft", "1.3.9", self.pending)
            for locale in self.locales["draft"]:
                self.images[f"old-{locale}"] = b"old"
                self.placements[f"old-{locale}"] = {"image": f"old-{locale}", "locale": locale, "display": "IPHONE", "at": -9e6}
        opened = {"REJECTED": "UNRESOLVED_ISSUES", "READY_FOR_REVIEW": "READY_FOR_REVIEW", "WAITING_FOR_REVIEW": "WAITING_FOR_REVIEW"}
        if self.pending in opened:
            self.submissions["earlier"] = {"state": opened[self.pending], "items": {"earlier-item": {"version": "draft", "state": self.pending}}}
        self.submissions["event"] = {"state": "READY_FOR_REVIEW", "items": {"event-item": {"version": None, "state": "READY_FOR_REVIEW"}}}

    def new(self, kind):
        return f"{kind}-{next(self.ids)}"

    def add_version(self, identifier, name, state):
        self.versions[identifier] = {"name": name, "state": state, "build": None, "type": "MANUAL"}
        self.locales[identifier] = [f"{identifier}-en", f"{identifier}-sv"]

    def date(self, at):
        return (datetime(2026, 1, 1, tzinfo=timezone(timedelta(hours=-8))) + timedelta(seconds=at)).isoformat()

    def receive_build(self, number):
        self.builds.append({"id": f"build-{number}", "version": VERSION, "number": number, "at": self.now, "state": "FAILED" if self.rejection else "COMPLETE"})
        if self.faults and self.chance.random() < 0.2:
            raise LostAcknowledgement

    def sleep(self, seconds):
        self.now += seconds

    def open(self, request, timeout):
        url = urlsplit(request.full_url)
        key = request.get_method(), request.full_url
        fault = self.chance.choice(["refused", "limited", "failed", "dropped", "lost"]) if self.faults and self.chance.random() < 0.2 and self.streak.get(key, 0) < 3 else None
        self.streak[key] = self.streak.get(key, 0) + 1 if fault else 0
        if fault == "dropped":
            raise RemoteDisconnected("Remote end closed connection without response")
        if fault in {"refused", "limited", "failed"}:
            self.fail(request, {"refused": 401, "limited": 429, "failed": 500}[fault])
        data = json.loads(request.data)["data"] if request.data and url.netloc != "upload.example" else request.data
        status, body = (200, None) if url.netloc == "upload.example" else self.answer(request.get_method(), url.path.removeprefix("/v1/"), dict(parse_qsl(url.query)), data)
        if fault == "lost":
            if request.get_method() == "POST" and url.path.endswith("appAssetLibraryImages"):
                self.lost_images.add(body["id"])
            raise ConnectionResetError("Connection reset by peer")
        if status >= 400:
            self.fail(request, status)
        return io.BytesIO(b"" if body is None else json.dumps({"data": body}).encode())

    def fail(self, request, status):
        raise urllib.error.HTTPError(request.full_url, status, "failed", HTTPMessage(), io.BytesIO(b"{}"))

    def answer(self, method, path, query, data):
        app = query.get("filter[app]") or (re.match(r"apps/(\w+)/", path) or [None, None])[1]
        if app:
            self.touched_apps.add(app)
        for pattern, handler in self.ROUTES:
            if found := re.fullmatch(pattern, f"{method} {path}"):
                return handler(self, query, data, *found.groups())
        raise AssertionError(f"Unexpected request: {method} {path}")

    def list_apps(self, query, data):
        return 200, [{"id": i, "attributes": {"bundleId": b}} for i, b in self.apps if b.startswith(query["filter[bundleId]"])]

    def list_versions(self, query, data, app):
        return 200, [self.version(i) for i in self.versions]

    def version(self, identifier):
        version = self.versions[identifier]
        return {"id": identifier, "attributes": {"versionString": version["name"], "appVersionState": version["state"], "releaseType": version["type"]}}

    def create_version(self, query, data):
        identifier = self.new("version")
        if any(v["state"] not in asc.RELEASED for v in self.versions.values()):
            return 409, None
        self.add_version(identifier, data["attributes"]["versionString"], "PREPARE_FOR_SUBMISSION")
        return 201, self.version(identifier)

    def read_version(self, query, data, identifier):
        return 200, self.version(identifier)

    def change_version(self, query, data, identifier):
        version = self.versions[identifier]
        if version["state"] not in asc.EDITABLE:
            return 409, None
        version["name"] = data["attributes"].get("versionString", version["name"])
        return 200, self.version(identifier)

    def choose_build(self, query, data, identifier):
        self.versions[identifier]["build"] = data["id"]
        return 204, None

    def list_locales(self, query, data, identifier):
        return 200, [{"id": locale, "attributes": {"locale": locale[-2:]}} for locale in self.locales[identifier]]

    def matching_builds(self, query):
        names = {"filter[preReleaseVersion.version]": "version", "filter[cfBundleShortVersionString]": "version",
                 "filter[version]": "number", "filter[cfBundleVersion]": "number"}
        return [b for b in self.builds if all(b[names[k]] == v for k, v in query.items() if k in names)]

    def list_builds(self, query, data):
        return 200, [{"id": b["id"], "attributes": {"version": b["number"], "uploadedDate": self.date(b["at"]),
                      "processingState": "VALID" if self.now > b["at"] + 300 else "PROCESSING"}}
                     for b in self.matching_builds(query) if b["state"] == "COMPLETE" and self.now > b["at"] + 60]

    def list_uploads(self, query, data, app):
        return 200, [{"id": b["id"], "attributes": {"cfBundleVersion": b["number"], "createdDate": self.date(b["at"]),
                      "state": {"state": b["state"], "errors": [{"code": "90626", "description": self.rejection}]}}}
                     for b in reversed(self.matching_builds(query)) if self.now > b["at"] + 150]

    def list_prereleases(self, query, data):
        return 200, [{"attributes": {"version": b["version"]}} for b in self.builds]

    def list_groups(self, query, data):
        return 200, [{"id": "testers", "attributes": {"name": "Testers"}}]

    def add_groups(self, query, data, build):
        uploaded = next(b["at"] for b in self.builds if b["id"] == build)
        if self.now < uploaded + 400:
            return 404, None
        self.groups[build] = {g["id"] for g in data}
        return 204, None

    def beta_detail(self, query, data, build):
        return 200, {"attributes": {"externalBuildState": "WAITING_FOR_BETA_REVIEW" if build in self.beta_reviews else "READY_FOR_BETA_SUBMISSION"}}

    def review_beta(self, query, data):
        self.beta_reviews.append(data["relationships"]["build"]["data"]["id"])
        return 201, {"id": "beta-review"}

    def beta_notes(self, query, data, build):
        return 200, [{"id": "notes"}]

    def accept(self, query, data, *identifiers):
        return 200, {"id": "accepted"}

    def create_image(self, query, data):
        identifier = self.new("image")
        self.images[identifier] = data["attributes"]["fileName"]
        return 201, {"id": identifier, "attributes": {"uploadOperations": [{"url": f"https://upload.example/{identifier}", "offset": 0, "length": 1, "method": "PUT", "requestHeaders": []}]}}

    def read_image(self, query, data, identifier):
        placed = [{"id": p} for p, placement in self.placements.items() if placement["image"] == identifier]
        return 200, {"id": identifier, "relationships": {"placements": {"data": placed}}}

    def delete_image(self, query, data, identifier):
        return (204, None) if self.images.pop(identifier, None) else (404, None)

    def list_placements(self, query, data, locale):
        return 200, [{"id": i, "relationships": {"image": {"data": {"id": p["image"]}}}} for i, p in self.placements.items()
                     if p["locale"] == locale and p["display"] == query["filter[placementGroup]"]]

    def create_placement(self, query, data):
        identifier, related = self.new("placement"), data["relationships"]
        self.placements[identifier] = {"image": related["image"]["data"]["id"], "locale": related["appStoreVersionLocalization"]["data"]["id"],
                                       "display": data["attributes"]["placementGroup"], "at": self.now}
        return 201, {"id": identifier}

    def read_placement(self, query, data, identifier):
        return 200, {"attributes": {"state": "ACTIVE" if self.settled(identifier) else "PENDING"}}

    def settled(self, identifier):
        return self.now > self.placements[identifier]["at"] + 90

    def delete_placement(self, query, data, identifier):
        return (204, None) if self.placements.pop(identifier, None) else (404, None)

    def list_submissions(self, query, data):
        listed = []
        for identifier, submission in self.submissions.items():
            version = next((i["version"] for i in submission["items"].values() if i["version"]), None)
            if submission["state"] in query["filter[state]"].split(","):
                listed.append({"id": identifier, "attributes": {"state": submission["state"]}, "relationships": {
                    "appStoreVersionForReview": {"data": version and {"id": version}}}})
        return 200, listed

    def create_submission(self, query, data):
        identifier = self.new("submission")
        self.submissions[identifier] = {"state": "READY_FOR_REVIEW", "items": {}}
        return 201, {"id": identifier}

    def list_items(self, query, data, submission):
        return 200, [{"id": i, "attributes": {"state": item["state"]}, "relationships": {"appStoreVersion": {"data": item["version"] and {"id": item["version"]}}}}
                     for i, item in self.submissions[submission]["items"].items()]

    def create_item(self, query, data):
        version = data["relationships"]["appStoreVersion"]["data"]["id"]
        if not self.versions[version]["build"] or not all(self.settled(i) for i, p in self.placements.items() if p["locale"] in self.locales[version]):
            return 409, None
        self.submissions[data["relationships"]["reviewSubmission"]["data"]["id"]]["items"][self.new("item")] = {"version": version, "state": "READY_FOR_REVIEW"}
        self.versions[version]["state"] = "READY_FOR_REVIEW"
        return 201, {"id": "item"}

    def delete_item(self, query, data, identifier):
        for submission in self.submissions.values():
            if item := submission["items"].pop(identifier, None):
                self.versions[item["version"]]["state"] = "PREPARE_FOR_SUBMISSION"
                return 204, None
        return 404, None

    def submit(self, query, data, identifier):
        submission = self.submissions[identifier]
        submission["state"] = "WAITING_FOR_REVIEW"
        for item in submission["items"].values():
            if item["version"]:
                self.versions[item["version"]]["state"] = "WAITING_FOR_REVIEW"
        return 200, {"id": identifier}

    ROUTES = [
        (r"GET apps", list_apps), (r"GET apps/(\w+)/appStoreVersions", list_versions), (r"POST appStoreVersions", create_version),
        (r"GET apps/\w+/assetLibrary", accept), (r"GET apps/(\w+)/buildUploads", list_uploads), (r"GET preReleaseVersions", list_prereleases),
        (r"GET appStoreVersions/([\w-]+)", read_version), (r"PATCH appStoreVersions/([\w-]+)", change_version),
        (r"PATCH appStoreVersions/([\w-]+)/relationships/build", choose_build), (r"GET appStoreVersions/([\w-]+)/appStoreVersionLocalizations", list_locales),
        (r"PATCH appStoreVersionLocalizations/([\w-]+)", accept), (r"GET builds", list_builds), (r"GET betaGroups", list_groups),
        (r"POST builds/([\w.-]+)/relationships/betaGroups", add_groups), (r"GET builds/([\w.-]+)/buildBetaDetail", beta_detail),
        (r"GET builds/([\w.-]+)/betaBuildLocalizations", beta_notes), (r"PATCH betaBuildLocalizations/([\w-]+)", accept),
        (r"POST betaAppReviewSubmissions", review_beta), (r"POST appAssetLibraryImages", create_image), (r"PATCH appAssetLibraryImages/([\w-]+)", accept),
        (r"GET appAssetLibraryImages/([\w-]+)", read_image), (r"DELETE appAssetLibraryImages/([\w-]+)", delete_image),
        (r"GET appStoreVersionLocalizations/([\w-]+)/placements", list_placements), (r"POST appAssetLibraryPlacements", create_placement),
        (r"GET appAssetLibraryPlacements/([\w-]+)", read_placement), (r"DELETE appAssetLibraryPlacements/([\w-]+)", delete_placement),
        (r"POST appAssetLibraryPlacementOrderingRequests", accept), (r"GET reviewSubmissions", list_submissions), (r"POST reviewSubmissions", create_submission),
        (r"GET reviewSubmissions/([\w-]+)/items", list_items), (r"POST reviewSubmissionItems", create_item),
        (r"DELETE reviewSubmissionItems/([\w-]+)", delete_item), (r"PATCH reviewSubmissionItems/([\w-]+)", accept),
        (r"PATCH reviewSubmissions/([\w-]+)", submit),
    ]


class Release:
    def __init__(self, store, root):
        self.store, self.root = store, root
        self.upload_started, self.number, self.done = "", None, set()
        (root / "notes.md").write_text("Better.")
        for display, count in DISPLAYS.items():
            (root / "slides" / display).mkdir(parents=True)
            for position in range(count):
                (root / "slides" / display / f"{position}.png").write_bytes(b"x")

    def command(self, *arguments):
        output = io.StringIO()
        with patch.object(asc, "DEADLINE", self.store.now + 40 * 60), contextlib.redirect_stdout(output):
            asc.main(*arguments)
        return output.getvalue().split()

    def upload(self):
        began = self.store.date(self.store.now)
        self.number, state = self.command("build-number", VERSION, self.upload_started)
        if state == "new":
            self.store.sleep(600)
            self.upload_started = self.upload_started or began
            self.store.receive_build(self.number)

    def run(self):
        jobs = {
            "check-version": lambda: self.command("check-version", VERSION),
            "testflight": self.upload,
            "testflight-review": lambda: self.command("testflight", VERSION, self.number, self.root / "notes.md"),
            "app-store": lambda: self.command("app-store", VERSION, self.number, self.root / "none", self.root / "slides", self.root / "notes.md"),
        }
        for name, job in jobs.items():
            if name not in self.done:
                job()
                self.done.add(name)


@contextlib.contextmanager
def connected(store):
    class OneWorker(asc.concurrent.futures.ThreadPoolExecutor):
        def __init__(self, workers):
            super().__init__(1)

    environment = {"APP_STORE_CONNECT_KEY_ID": "key", "APP_STORE_CONNECT_ISSUER_ID": "issuer", "APP_STORE_CONNECT_KEY_PATH": "path", "APP_BUNDLE_ID": "example.App"}
    with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, environment), patch("sys.stderr", new_callable=io.StringIO), \
         patch.object(asc, "token", return_value="token"), patch.object(asc.time, "sleep", store.sleep), \
         patch.object(asc.time, "monotonic", lambda: store.now), patch.object(asc.urllib.request, "urlopen", store.open), \
         patch.object(asc.random, "uniform", return_value=1), patch.object(asc.concurrent.futures, "ThreadPoolExecutor", OneWorker):
        yield Release(store, Path(root))


class ReleaseTests(unittest.TestCase):
    def finish(self, store, release):
        for attempt in range(8):
            store.faults = attempt < 6
            try:
                return release.run()
            except (LostAcknowledgement, asc.RequestFailed) as failure:
                if isinstance(failure, asc.RequestFailed):
                    unanswered = failure.status is None or failure.status >= 500
                    self.assertTrue(unanswered and str(failure).startswith("POST") and "/relationships/" not in str(failure),
                                    f"Only an unanswered creation may stop a job: {failure}")
                store.sleep(60)
                if store.chance.random() < 0.3:
                    release.done.clear()
        self.fail("The release does not finish even when Apple answers everything")

    def test_interrupted_and_repeated_releases_end_as_one_clean_release(self):
        for seed in range(80):
            store = AppStore(random.Random(seed))
            untouched = store.pending in {"WAITING_FOR_REVIEW", "PENDING_DEVELOPER_RELEASE"}
            before = json.dumps([store.versions, store.submissions], sort_keys=True)
            with self.subTest(seed=seed, pending=store.pending, live=store.live), connected(store) as release:
                self.finish(store, release)
                self.assertEqual({"phone"}, store.touched_apps)
                uploaded = [b["id"] for b in store.builds if b["at"] >= 0]
                self.assertEqual([f"build-{release.number}"], uploaded)
                self.assertEqual({uploaded[0]: {"testers"}}, store.groups)
                self.assertEqual("READY_FOR_REVIEW", store.submissions["event"]["state"])
                if untouched:
                    self.assertEqual(before, json.dumps([store.versions, store.submissions], sort_keys=True))
                    continue
                identifier, version = next((i, v) for i, v in store.versions.items() if v["name"] == VERSION)
                self.assertEqual(uploaded[0], version["build"])
                self.assertEqual(store.live, version["state"] in SUBMITTED)
                for locale, (display, count) in itertools.product(store.locales[identifier], DISPLAYS.items()):
                    shown = [store.images[p["image"]] for p in store.placements.values() if (p["locale"], p["display"]) == (locale, display)]
                    self.assertEqual([f"{position}.png" for position in range(count)], shown)
                placed = {p["image"] for p in store.placements.values()}
                self.assertEqual(set(), store.images.keys() - placed - store.lost_images)

    def test_a_rejected_upload_stops_the_release_with_the_reason_from_apple(self):
        store = AppStore(random.Random(1), faults=False, rejection="Invalid Siri Support")
        with connected(store) as release, self.assertRaisesRegex(SystemExit, "Invalid Siri Support"):
            release.run()
        self.assertLess(store.now, 15 * 60)


if __name__ == "__main__":
    unittest.main()
