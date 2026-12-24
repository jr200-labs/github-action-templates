#!/usr/bin/env bash
set -euo pipefail

arch=$(uname -m)
os=$(sw_vers -productVersion)
printf 'macOS %s (%s)\n' "$os" "$arch"
if [[ $arch != arm64 || ! $os =~ ^([1-9][0-9]*)(\.|$) ]] || (( BASH_REMATCH[1] < 27 )); then
  echo '::error::Use a native arm64 runner on macOS 27 or newer. Check the hosted profile or update Scotty.'
  exit 1
fi
xcode=$(xcodebuild -version) || {
  echo '::error::Install Xcode 27 or newer and check xcode-select and DEVELOPER_DIR.'
  exit 1
}
printf '%s\n' "$xcode"
if [[ ! $xcode =~ ^Xcode[[:space:]]([1-9][0-9]*)([.[:space:]]|$) ]] || (( BASH_REMATCH[1] < 27 )); then
  echo '::error::Select Xcode 27 or newer. Check xcode-select and DEVELOPER_DIR.'
  exit 1
fi

if [[ $REQUIRE_IOS_RUNTIME == true ]]; then
  xcrun simctl list runtimes --json | python3 -c '
import json, sys
available = [r["identifier"] for r in json.load(sys.stdin)["runtimes"]
             if r.get("isAvailable") and r["identifier"].startswith("com.apple.CoreSimulator.SimRuntime.iOS-")]
if not available:
    sys.exit("::error::Install an iOS simulator runtime in Xcode Settings > Components for the selected Xcode.")
print("Available iOS runtimes", *available)
'
fi
