# Architecture

## Goals

- One SwiftUI app for iPhone and iPad that ships from a pushed tag to a
  prepared App Store version with no manual step before App Review.
- Logic that another client could reuse lives in Core and builds on Linux.

## Decisions

- **JSON Xcode project, no generator.** Xcode 27.2 writes `project.xcproj` by
  default. It diffs and edits as plain JSON, and synchronized folders pick up
  new files, so a generator such as Tuist would add a tool without adding a
  benefit.
- **Core as a Foundation-only package.** The app's rules test in seconds on
  Linux, and an Android (Swift SDK for Android), web (Wasm) or server client can
  reuse them. A tracer path, the days left in the year, runs through Core from
  the start.
- **Cloud signing.** Releases archive unsigned and export with an App Store
  Connect key, so CI holds no certificate or profile. `entitlements.json` says
  what each bundle claims, and the release checks the export against it.
- **Sign nested frameworks before app bundles.** The unsigned archive can
  contain linker ad-hoc signatures or unsigned frameworks. Ad-hoc sign every
  embedded framework deepest first before sealing app bundles, including code
  inside extensions. Xcode's cloud export then replaces these signatures;
  reject the export unless every framework has an Apple Distribution authority.
  An entitlement check alone missed an invalid Sentry signature during Pingo's
  migration. Removing signatures instead leaves nested code unsigned before
  app signing, so it is not the shared signing path.
- **Hosted release runners.** Signing and uploads run on GitHub's macOS
  runners. A private repository compiles CI on its own Mac runner to save
  billed minutes, and fails rather than fall back to them.
- **One Xcode pin.** `.xcode-version` names the Xcode for CI and the release;
  `select-xcode` fails on a runner without it, so CI never passes on a
  different compiler from the release's.
- **Locked packages on clean runners.** Resolve the committed package versions
  before archiving; `-skipPackageUpdates` needs packages already fetched even
  with `-onlyUsePackageVersionsFromResolvedFile`.
- **Admission before credentials.** `testflight` holds the App Store Connect
  key and runs the tag's build scripts, so it starts only after `admit` has
  checked the tag; within one job, a later step is no boundary against code an
  earlier one ran. Tagging a commit whose CI has already passed makes admission
  take seconds. An unprivileged archive job handing its archive to the
  privileged one would overlap the CI wait at the cost of an artifact transfer;
  measure that before adding it.
- **Build numbers from the commit count.** Apple requires a build number to be
  unique within one iOS version, not across versions: 1,805 uploads in this
  account include many accepted lower numbers under a newer version, and no
  version and number accepted twice. `git rev-list --count` is the same in
  every attempt, so a rerun asks Apple for exactly its own build and a second
  upload can only be refused. Reserving the next number from Apple's list
  needed another job, a record of which attempt had started uploading and a
  15-minute wait, and rerunning all jobs after an upload never found it. A Mac
  app needs numbers that rise across versions; one with higher numbers already
  in the store adds a constant.
- **Upload the checked export.** One cloud-signed export is checked and
  uploaded with `altool`. Exporting again with `destination` `upload` signed
  a second time, about 2.5 minutes on hosted runners in RemoteCoder's iOS
  release, and shipped bytes nobody checked.
- **Confirm screenshot readiness.** Only Apple's `ACTIVE` and documented parent
  review states finish preparation. Treating every state except
  `ASSET_PROCESSING` as ready let a `PENDING` iPhone placement pass while its
  image was still processing.
- **Real Simulator screenshots, driven by the app.** The Debug capture root
  reaches each catalog case through the app's real root and navigation using
  deterministic fixtures. It waits for consecutive matching drawn frames and
  signals the driver, which captures the Simulator with its system chrome and
  presented sheets. The app loads the PNG and encodes the thumbnail concurrently
  while clearing the root before the next case. The driver sets the appearance
  and status bar, bounds the whole capture and terminates failed launches. In-app window snapshots omit system UI; UI tests add a runner and
  navigation overhead. This handshake keeps one catalog and one launch while
  preserving fidelity. Animated and clock-driven fixtures must be frozen;
  otherwise frame stability cannot prove readiness. A screen whose asynchronous
  data or sheet has not appeared yet must signal its own readiness first.
- **One warm simulator per Mac and device type.** `ui-previews` keeps one
  booted simulator for every app on the Mac that previews on the same device,
  identified by the UDID recorded in `~/Library/Caches/ui-previews/` rather
  than by name, and holds its lock only while installing and capturing. It
  replaces that simulator when a newer runtime for the device is installed.
  Builds and output stay in each checkout's `.local/`, so parallel worktrees
  build concurrently and never capture each other's app. A simulator per
  checkout would multiply booted simulators, each costing gigabytes of memory;
  one simulator for all device types would be recreated and cold-booted
  whenever apps on different devices alternate. Runtimes are chosen among plain iOS runtimes only; a
  device-specific runtime also reports the iOS platform but cannot run other
  devices. An app that frames its slides with SwiftUI draws them through
  `ImageRenderer.render` into its own Core Graphics bitmap: on hosted runners
  `ImageRenderer.cgImage` returned fully transparent images in four of five of
  AgenTTY's CI captures.
- **Capture beside the build.** The release's `screenshots` job needs only
  `admit`, holds no credentials and hands its slides to `app-store` as an
  artifact, so App Review waits for neither a capture after TestFlight nor a Mac
  for the App Store Connect calls. It adds one hosted macOS job beside
  `testflight` for the length of a capture.
- **App Store captures on the same simulators, one at a time.** `capture
  app-store` builds, then captures each display and shuts its simulator down.
  Hosted CI keeps the simulators a push to main left settled in the Actions
  cache, because nearly all of a hosted capture is a new simulator settling;
  the release restores no cache, so its images come from new ones. Disposable
  simulators for local captures needed a second lifecycle for screens that
  come from fixtures anyway. Booting beside the build starved the build, and
  capturing both displays at once exceeded the deadline. Setting the
  appearance before the deadline starts waits out the settling.
- **Freshness from the incremental build.** Every round runs `xcodebuild`
  instead of skipping it on a hash of chosen source files. Such a stamp misses
  inputs it does not list, such as the package lock, assets and the Xcode
  version, and returns stale screens. Resolve locked packages again when
  `Package.resolved` changes; a clean build also resolves them before building.

- **Store text from files.** Optional `Apple/AppStore/metadata/<locale>/*.txt`
  (description, keywords, promotional text, support URL, name, subtitle and
  privacy URL) is applied to the prepared version, sending only fields that
  differ; an app info that is no longer editable keeps its name, subtitle and
  privacy URL. Editing text in App Store Connect by hand would drift from the
  repository and be overwritten by nothing. AgenTTY carried this first.
- **One Xcode locally too.** The justfile exports the `DEVELOPER_DIR` that
  `select-xcode` finds for `.xcode-version` unless the caller sets one, so local
  recipes compile with the release's Xcode rather than whichever is selected.

Record each later decision here with the alternatives it beat.

## Expensive to change

- The bundle ID, once the App Store Connect app record exists.
- The folder names `Core` and `Apple`, once other clients or workflows depend
  on them.
