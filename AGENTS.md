# Starter

Starter is a minimal iPhone and iPad app that shows the days left in the year.
Replace this paragraph with what the app is and who uses it, replace the
days-left screen and Core's tracer with the product's own, and keep the rest of
this file true as the app grows. Read the
[architecture record](docs/architecture.md) before changing a boundary, the
capture or the release.

## Layout

| Path | Owns |
|---|---|
| `Core/` | `StarterCore`, the client-independent logic: Foundation only, tested on Linux in CI |
| `Apple/Starter.xcodeproj` | The Xcode project in the JSON `project.xcproj` format; edit it as JSON or in Xcode |
| `Apple/App/` | The app target's code and assets, a synchronized folder: new files need no project edit |
| `Apple/Config/` | `Starter.xcconfig` for build settings and identity, `entitlements.json` for what each shipped bundle claims, `ExportOptions.plist` |
| `Apple/AppStore/` | `capture`, which takes the App Store screenshots and the UI previews, and optional `metadata/<locale>/*.txt` store text |
| `scripts/xcodebuild` | The project, scheme and package-lock flags of every local, CI and release build |
| `scripts/release-tag` | Which version tags may release, and their notes |
| `scripts/sign-bundles` | Signing the archive's bundles before export and checking the export before upload |
| `scripts/app-store-connect` | Version checks, TestFlight and App Store preparation |
| `.xcode-version`, `scripts/select-xcode` | The one Xcode that local recipes, CI and the release build with |

- The app depends on Core, never the reverse. Another client, such as Android,
  web or a server, becomes a sibling of `Apple/` and reuses Core or talks to it
  through a written contract.
- An extension is a target beside `App/` with its entry in
  `Apple/Config/entitlements.json`; the release rejects a map that misses a
  bundle. Entitlement files may use `$(APP_BUNDLE_ID)` and nothing else.
- Add Mac only when the app ships there, together with its archive and
  screenshots in the release.
- Developer overrides go in the ignored `Apple/Config/Local.xcconfig`, started
  from `Local.xcconfig.example`. Derived output goes in the ignored `.local/`.

## Commands

| Command | Does |
|---|---|
| `just test` | Test Core |
| `just build` | Compile the app for iOS without signing |
| `just check-scripts` | Lint the workflows and scripts and test the scripts offline; needs `uv` |
| `just screenshots` | Capture the App Store screenshots into `.local/screenshots/` |
| `just ui-previews [screen…]` | Render the app's screens, all by default, into `.local/ui-previews/`; takes `--appearance light` and `--device ipad` |
| `just ui-previews-stop` | Shut down the warm simulators when the UI work ends |

## UI previews

After each UI change, run `just ui-previews` and read every screen of the
`sheet.jpg` its JSON names; open a PNG only for detail. A frame shows layout and
rendering, system chrome and sheets included. Check interaction, animation, an
extension's real host and performance on a device.

- `CaptureScreen` in `Apple/App/Capture.swift` is the one catalog of screens.
  Give every main screen and state its case as it lands, such as empty, loaded
  and error. `APP_STORE_SCREENS` in `capture` picks the App Store screenshots.
- A case reaches the real screen through the app's root and navigation with
  deterministic fixtures: no network, clock, permission prompt or stored data.
  Freeze animated and clock-driven views, and present sheets as sheets. A screen
  that loads asynchronously must hold back its frame until its fixture is on
  screen, because the capture proceeds once two drawn frames match.
- The release replaces only the placement groups in `APP_STORE_DISPLAYS`. An app
  whose live version shows screenshots in another group, such as
  `IPHONE_DYNAMIC_ISLAND_LARGE_PROFILE`, captures that group instead of leaving
  it stale.
- Store captures shut down each shared simulator under its lock.
- Keep a warm round within seconds; the JSON splits it into build and capture.

## CI and release

GitHub bills hosted runners for private repositories. A private repository
therefore builds and releases on its own Mac runner, named by the
`MAC_CI_RUNNER` variable as a JSON label array, and fails without it. Its Linux
jobs use the label in `LINUX_CI_RUNNER` when that is set. `SIGNING_KEYCHAIN_SETUP`
is a command that unlocks a Mac's signing keychain before the export. CI reuses successful checks on an identical
Git tree from this repository. Releases use the same screenshots, kept for
seven days. Rerun all CI jobs on main to refresh them.

To release, push an annotated `MAJOR.MINOR.PATCH` tag, higher than every other
version tag, on a commit that a push to `main` ended on. Its message is a
Markdown list of the user-visible changes, every line starting with `- ` and
holding one short sentence. It becomes What to Test, What's New and the GitHub
release notes verbatim.

[`release.yml`](.github/workflows/release.yml) then uploads to TestFlight,
submits the build for beta review when the app has external groups, prepares
the App Store version with manual release and submits it for App Review once
the app has a release.

- The first App Review submission and every App Store release stay manual.
- A version waiting for or in review is never withdrawn. The newer tag's
  `app-store` job ends with a notice; rerun it once that version is released.
- After a transient failure, rerun the failed jobs, in the tag's own run,
  and only while that tag is still the newest version. A fix ships as the next
  patch.
- The iOS build number is the commit count at the tag. A full rerun checks
  for that exact version and build before archiving again.
- A server deploys from a job on its own machine's runner, and the upload waits
  for its version where `release.yml` marks the spot.

Before the first tag:

- Create the App Store Connect app record with its beta description, feedback
  email and review contact, and external TestFlight groups only for real
  external testers.
- Give the `testflight` environment, limited to version tags, the variables
  `DEVELOPMENT_TEAM` and `APP_BUNDLE_ID` and the secrets
  `APP_STORE_CONNECT_KEY` (the P8 file's contents), `APP_STORE_CONNECT_KEY_ID`
  and `APP_STORE_CONNECT_ISSUER_ID`.
- Register the capabilities the entitlements use, App Groups included, on the
  App IDs.
- `ITSAppUsesNonExemptEncryption = NO` in `Starter.xcconfig` declares that the
  app uses only exempt encryption. Change it when that stops being true.

## Template

This section applies only to
[app-template](https://github.com/emileberhard/app-template) itself; apps
created from it drop it. `Starter` is the placeholder that creation renames in
file contents and paths, so use it only where the app's name belongs, and only
in that spelling. Creation cuts this file and the README at their `## Template`
heading, so keep it last. Keep the template buildable, generic and free of
product-specific code.
