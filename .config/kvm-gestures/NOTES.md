# GLKVM kiosk + trackpad gestures — where we left off (2026-08-26)

## Working
- **Scroll sensitivity** (fixed): `~/glkvm.sh` writes `general.oscpu.override="Intel Mac OS X 10.15"`
  and `mousewheel.default.delta_multiplier_x/y = 6` into the kiosk Firefox profile.
  GL's `kvmPage.js` branches on `is_mac`, and `is_mac` reads `navigator.oscpu` FIRST — that is
  why `general.platform.override` did nothing. Without the flip, GL sends one wheel tick per
  wheel *event* with the magnitude discarded, so no delta scaling of any size helps.
- **Gestures**: `~/kvm-gestures.py`, opt-in via `glkvm.sh -g`. Swipes, edge swipes, taps,
  double taps, clicks, TipTap. Injection goes through `/dev/uinput` (udev rule in
  `/etc/udev/rules.d/99-kvm-gestures.rules`, confirmed `crw-rw---- root kvminput`).
  That rule grants read on the pad node alone, so the blanket `input` group is gone
  and the keyboard nodes stay unreadable. Installed by `install-glkvm.sh`, which is
  kept out of the general `install.sh`.
  Do NOT go back to wtype: its synthetic keymap makes `event.code` wrong, and GL forwards
  `event.code`, so every gesture arrived at the Mac as **Escape**.
- Active profile: `gestures.yaml` (macOS). Log: `~/.kiosk-gestures.log`, first lines say
  `injecting via: uinput` when healthy.

## Open threads
1. `edge_swipe_from_right` is recognised but **blank** — intended for Notification Center,
   waiting on a BTT keyboard trigger. The combo to bind is noted in `gestures.yaml`.
2. **Control Center** has no reachable shortcut: it is Globe/Fn+C, and Fn is not in the HID
   keyboard usage page (Apple sends it on a vendor page) nor in GL's 110-key map. Options:
   a BTT action on a normal combo, Karabiner mapping a spare key to `fn`, or just clicking
   the menu bar. `edge_swipe_from_left` is free if you want to point a gesture at it.
3. Unmapped and available: all four `swipe_4_*`, `tap_3`, `tap_4`, `double_tap_4`.
   `click_3` is deliberately blank — a 3-finger click is also a middle click to libinput,
   which the KVM forwards to the target as well.
4. No `windows.yaml` yet. `template.yaml` has every gesture with Windows examples ready;
   run it with `glkvm.sh -c ~/.config/kvm-gestures/windows.yaml`.

## Tools
- `~/kvm-gestures.py --debug` — print gestures, send nothing.
- `~/kvm-gestures.py --show` — effective shortcut table.
- `~/kvm-gestures.py --selftest` — 27 synthetic cases, no hardware. Run after any edit.
- `~/keytest.html` — every keydown Firefox receives (code/key/modifiers). This is what
  exposed the wtype bug: compare a real keypress against a gesture.
- `~/wheeltest.html` — wheel events + the tick count GL would send, running GL's own algorithm.
- Check Firefox prefs without disturbing the kiosk:
  `firefox --headless --no-remote --profile <copy of ~/.kiosk-firefox> --screenshot out.png URL`

## Fragile
Both fixes depend on GL's minified bundle: the `is_mac`/`oscpu` sniff and the `event.code`
keymap. A firmware update that reships `kvmPage.js` / `index-*.js` can silently undo either.
Symptoms: scrolling goes hypersensitive again, or gestures start sending Escape.
