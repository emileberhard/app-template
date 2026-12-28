# The Xcode that .xcode-version names, as CI and the release use; callers may explicitly override it.
export DEVELOPER_DIR := if os() == "macos" { shell('if [ -n "${DEVELOPER_DIR:-}" ]; then echo "$DEVELOPER_DIR"; else scripts/select-xcode; fi') } else { "" }

default:
    @just --list

test:
    swift test --package-path Core

check-scripts:
    scripts/check

build:
    scripts/xcodebuild .local/build build -configuration Debug -destination generic/platform=iOS CODE_SIGNING_ALLOWED=NO

screenshots:
    Apple/AppStore/capture app-store

[positional-arguments]
ui-previews *args:
    Apple/AppStore/capture previews "$@"

ui-previews-stop:
    Apple/AppStore/capture stop
