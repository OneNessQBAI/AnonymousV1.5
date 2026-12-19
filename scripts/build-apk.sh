#!/usr/bin/env bash
# Build the Bubblewrap TWA that wraps the PWA as an Android app.
#
# Requirements: the Android SDK (ANDROID_HOME), a JDK 17+, and the
# Bubblewrap CLI:
#
#   npm install -g @bubblewrap/cli
#
# The APK is written to artifacts/AnonymousV1.5.apk and served by the API
# at /download/apk.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TWA_DIR="${REPO_ROOT}/web/twa"
OUT_DIR="${REPO_ROOT}/artifacts"
APK="${OUT_DIR}/AnonymousV1.5.apk"

HOST="${ASSETLINKS_ORIGIN:-}"
PACKAGE="${ANDROID_PACKAGE:-com.onenessqbai.anonymousv15}"
KEYSTORE="${TWA_DIR}/keystore.jks"
KEY_ALIAS="${ANDROID_KEY_ALIAS:-anon15}"

log() { printf '\033[00;32m[anon15]\033[0m %s\n' "$*"; }
fail() { printf '\033[00;31m[anon15]\033[0m %s\n' "$*" >&2; exit 1; }

[[ -n "${HOST}" ]] || fail "set ASSETLINKS_ORIGIN to the public origin of the PWA"
command -v bubblewrap >/dev/null 2>&1 || fail "bubblewrap is not installed (npm install -g @bubblewrap/cli)"
[[ -n "${ANDROID_HOME:-}" ]] || fail "ANDROID_HOME is not set"
[[ -f "${KEYSTORE}" ]] || fail "no keystore at ${KEYSTORE} (keytool -genkeypair -keystore ...)"

log "building the web bundle"
cd "${REPO_ROOT}/web"
node scripts/make-icons.mjs
npm run export

log "generating the bubblewrap project"
mkdir -p "${TWA_DIR}" "${OUT_DIR}"
cat > "${TWA_DIR}/twa-manifest.json" <<JSON
{
  "packageId": "${PACKAGE}",
  "host": "${HOST}",
  "name": "Anonymous V1.5",
  "displayName": "Anonymous V1.5",
  "startUrl": "/",
  "iconUrl": "/icons/icon-512.png",
  "splashScreenFadeOutDuration": 300,
  "backgroundColor": "#07090b",
  "themeColor": "#00ff9c",
  "navigationColor": "#07090b",
  "navigationBarColor": "#07090b",
  "display": "standalone",
  "orientation": "portrait",
  "preferDarkTheme": true,
  "launcherName": "ANON15",
  "splashScreen": "/icons/icon-512.png",
  "keyStorePath": "${KEYSTORE}",
  "keyStoreAlias": "${KEY_ALIAS}",
  "keyStorePassword": "${ANDROID_KEYSTORE_PASSWORD:-}",
  "signingKeyAlias": "${KEY_ALIAS}",
  "signingKeyPath": "${KEYSTORE}",
  "signingKeyPassword": "${ANDROID_KEYSTORE_PASSWORD:-}"
}
JSON

bubblewrap build --manifest "${TWA_DIR}/twa-manifest.json" --output "${APK}"

log "writing the asset links"
cat > "${TWA_DIR}/assetlinks.json" <<JSON
[
  {
    "relation": ["delegate_permission/common.handle_all_urls"],
    "target": {
      "namespace": "android_app",
      "package_name": "${PACKAGE}",
      "sha256_cert_fingerprints": ["${ANDROID_SHA256:-}"]
    }
  }
]
JSON

log "built ${APK}"
