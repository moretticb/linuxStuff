#!/bin/bash
# GL.iNet Comet Pro (RM10) thin-client kiosk.
# Run from a bare TTY:  ./glkvm.sh  [url]
set -euo pipefail

KVM_URL="${1:-${KVM_URL:-https://192.168.2.3}}"
PROFILE="$HOME/.kiosk-firefox"

# Sandybridge: iHD is Broadwell+, i965 is ours. /etc/environment may already
# set this; exporting here keeps the script self-contained.
export LIBVA_DRIVER_NAME=i965
# VAAPI in the RDD process needs the sandbox relaxed on some Mesa/libva combos.
export MOZ_DISABLE_RDD_SANDBOX=1

mkdir -p "$PROFILE"

# Written every run so the kiosk profile can't drift.
cat > "$PROFILE/user.js" <<'PREFS'
// --- hardware decode / compositing (the fan levers) ---
user_pref("media.hardware-video-decoding.force-enabled", true);
user_pref("media.ffmpeg.vaapi.enabled", true);
user_pref("gfx.webrender.all", true);

// --- RAM: single site, no isolation needed ---
user_pref("fission.autostart", false);
user_pref("dom.ipc.processCount", 1);
user_pref("browser.cache.disk.enable", false);
user_pref("browser.sessionstore.resume_from_crash", false);
user_pref("accessibility.force_disabled", 1);

// --- background work: none of it earns its power on a kiosk ---
user_pref("toolkit.telemetry.enabled", false);
user_pref("toolkit.telemetry.unified", false);
user_pref("datareporting.healthreport.uploadEnabled", false);
user_pref("datareporting.policy.dataSubmissionEnabled", false);
user_pref("app.update.auto", false);
user_pref("app.shield.optoutstudies.enabled", false);
user_pref("browser.safebrowsing.malware.enabled", false);
user_pref("browser.safebrowsing.phishing.enabled", false);
user_pref("extensions.pocket.enabled", false);
user_pref("browser.shell.checkDefaultBrowser", false);

user_pref("browser.warnOnQuit", false);
user_pref("full-screen-api.warning.timeout", 0);   // no "press ESC" popup
user_pref("full-screen-api.warning.delay", -1);

// Harmless if the page never calls navigator.keyboard.lock() - GLKVM does not.
user_pref("dom.fullscreen.keyboard_lock.enabled", true);
user_pref("browser.startup.homepage_override.mstone", "ignore");
PREFS

exec cage -s -- firefox --kiosk --profile "$PROFILE" --new-instance "$KVM_URL"
