#!/bin/bash
# GL.iNet Comet Pro (RM10) thin-client kiosk.
# Run from a bare TTY:  ./glkvm.sh [url] [-g]
set -euo pipefail

KVM_URL="${KVM_URL:-https://192.168.2.3}"
PROFILE="$HOME/.kiosk-firefox"
GESTURES=""         # empty = daemon off. It types host-specific key combos, so it is opt-in.
GESTURES_CONFIG=""  # optional YAML gesture table; the daemon's own default is used if empty

usage() {
  cat <<'USAGE'
Usage: glkvm.sh [--kvm-url URL] [--enable-gestures]

  -u, --url, --kvm-url URL
        KVM address. Default https://192.168.2.3, or $KVM_URL from the environment.

  -g, --gestures, --enable-gestures
        Run the touchpad gesture daemon (~/kvm-gestures.py) for this session, so
        trackpad swipes/taps become key combos. OFF unless you ask for it: the combos
        it sends only mean anything on the machine the profile was written for.
        Log: ~/.kiosk-gestures.log

  -c, --gestures-config FILE
        Use FILE as the gesture table instead of ~/.config/kvm-gestures/gestures.yaml
        (which targets macOS). Implies --enable-gestures. Start a new one from
        ~/.config/kvm-gestures/template.yaml - every gesture, with macOS and Windows
        examples. Check one with: kvm-gestures.py --config FILE --show

  -h, --help
        Show this.

Examples:
  glkvm.sh                                  default KVM, no gestures
  glkvm.sh --enable-gestures                default KVM, Mac gestures on
  glkvm.sh --kvm-url https://10.0.0.5       another KVM, no gestures
  glkvm.sh https://10.0.0.5 -g              bare URL still works too
  glkvm.sh -c ~/.config/kvm-gestures/windows.yaml
                                            gestures for a Windows target
USAGE
}

while [ $# -gt 0 ]; do
  case "$1" in
    -u|--url|--kvm-url)
      [ $# -ge 2 ] || { echo "glkvm.sh: $1 needs a URL" >&2; exit 1; }
      KVM_URL="$2"; shift 2 ;;
    -g|--gestures|--enable-gestures) GESTURES="$HOME/kvm-gestures.py"; shift ;;
    -c|--gestures-config)
      [ $# -ge 2 ] || { echo "glkvm.sh: $1 needs a file" >&2; exit 1; }
      [ -r "$2" ] || { echo "glkvm.sh: cannot read gesture config $2" >&2; exit 1; }
      GESTURES_CONFIG="$2"; GESTURES="$HOME/kvm-gestures.py"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    -*) echo "glkvm.sh: unknown option $1" >&2; usage >&2; exit 1 ;;
    *) KVM_URL="$1"; shift ;;
  esac
done

# Sandybridge: iHD is Broadwell+, i965 is ours. /etc/environment may already
# set this; exporting here keeps the script self-contained.
export LIBVA_DRIVER_NAME=i965
# VAAPI in the RDD process needs the sandbox relaxed on some Mesa/libva combos.
export MOZ_DISABLE_RDD_SANDBOX=1

# Say out loud what this session is, so it is obvious which mode you are in.
if [ -n "$GESTURES" ]; then
  echo "glkvm: gestures ON  - table ${GESTURES_CONFIG:-~/.config/kvm-gestures/gestures.yaml (macOS)}"
  echo "glkvm:               log ~/.kiosk-gestures.log"
else
  echo "glkvm: gestures off - pass --enable-gestures (-g), or -c FILE for another host's table"
fi
echo "glkvm: url      $KVM_URL"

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

// --- touchpad scroll speed (Wayland: xorg.conf.d ScrollPixelDistance does NOT apply) ---
// GLKVM's kvmPage.js: xo = !(is_firefox && !is_mac). On Firefox/Linux it takes the branch
// that sends one wheel tick per wheel event, sign only, magnitude discarded - so no amount of
// delta scaling does anything. is_firefox is sniffed via mozInnerScreenX (unspoofable), but
// index.js computes is_mac from navigator.OSCPU first (a Firefox-only property, checked ahead
// of navigator.platform), so this is the pref that flips it to the accumulate branch:
user_pref("general.oscpu.override", "Intel Mac OS X 10.15");
// Now that magnitude counts: GL sends a tick when |accumulated deltaY * 5| >= 100, resetting
// the accumulator to 0 rather than subtracting. Measured raw: deltaMode 0, ~132 px/event,
// ~8 events/swipe - at full scale every event alone cleared the threshold, hence one tick per
// event. 6% puts ~2.5 events in each tick, so ~3 ticks/swipe. Ticks = sum|deltaY| * pct/2000.
user_pref("mousewheel.default.delta_multiplier_y", 6);
user_pref("mousewheel.default.delta_multiplier_x", 6);

user_pref("browser.warnOnQuit", false);
user_pref("full-screen-api.warning.timeout", 0);   // no "press ESC" popup
user_pref("full-screen-api.warning.delay", -1);

// Harmless if the page never calls navigator.keyboard.lock() - GLKVM does not.
user_pref("dom.fullscreen.keyboard_lock.enabled", true);
user_pref("browser.startup.homepage_override.mstone", "ignore");
PREFS

# Touchpad swipes -> key combos, only when -g asked for it. Started inside the cage session so it
# inherits WAYLAND_DISPLAY, and torn down with it: the trap covers Firefox exiting, cage dying
# and this script being signalled, and the daemon itself quits if it is ever orphaned. If it is
# missing or lacks input-group permission the kiosk runs as before. Log: ~/.kiosk-gestures.log
exec cage -s -- bash -c '
  gestures=$1; profile=$2; url=$3; cfg=$4
  if [ -x "$gestures" ]; then
    if [ -n "$cfg" ]; then set -- --config "$cfg"; else set --; fi
    "$gestures" "$@" >"$HOME/.kiosk-gestures.log" 2>&1 &
    trap "kill $! 2>/dev/null" EXIT INT TERM HUP
  fi
  firefox --kiosk --profile "$profile" --new-instance "$url"
' -- "$GESTURES" "$PROFILE" "$KVM_URL" "$GESTURES_CONFIG"
