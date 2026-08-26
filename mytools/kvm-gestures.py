#!/usr/bin/env python3
"""Turn local touchpad swipes into key combos, for the GLKVM kiosk.

The KVM protocol carries no gestures - only key/mouse events - and macOS builds
Mission Control et al from raw Multi-Touch contacts, which a HID mouse cannot
fake. So: recognise the swipe here, send the keyboard equivalent, let the KVM
forward that. Reads evdev directly (no libinput CLI, no python-evdev), and
injects through wtype on Wayland or xdotool on X, whichever session is live.

  ~/kvm-gestures.py            run it
  ~/kvm-gestures.py --debug    print gestures instead of sending them
  ~/kvm-gestures.py --list     list input devices
  ~/kvm-gestures.py --show     print the effective shortcut table and exit
  ~/kvm-gestures.py --config F use gesture table F (default ~/.config/kvm-gestures/gestures.yaml)
"""
import fcntl, glob, os, select, socket, struct, subprocess, sys, time

# --- what each swipe sends (defaults; a YAML config overrides all of this) ---------------------------------------------------
# (fingers, direction) -> ("mod+mod", "keysym").  Mods: ctrl alt shift super.
# Swipe direction is the way your FINGERS move; macOS Spaces are inverted on
# purpose (pushing content left reveals the Space to the right) - swap the two
# Ctrl+Left/Right lines if you use "natural scrolling" off on the Mac.
DEFAULT_GESTURES = {
    (3, "up"):    ("ctrl", "Up"),      # Mission Control
    (3, "down"):  ("ctrl", "Down"),    # App Expose
    (3, "left"):  ("ctrl", "Right"),   # next Space
    (3, "right"): ("ctrl", "Left"),    # previous Space
    # Two fingers STARTING at the edge of the pad and moving inward. Regular two-finger
    # scrolling that begins away from the edge is ignored, so this does not eat scrolling.
    # macOS has no default shortcut for Notification Center - bind this combo on the Mac
    # side (BTT keyboard trigger, or System Settings > Keyboard > Keyboard Shortcuts).
    (2, "edge-right"): ("ctrl+alt+shift", "n"),
    # (2, "edge-left"): ("ctrl+alt+shift", "b"),
    # Taps and clicks. Both need a Mac-side binding (BTT keyboard trigger) to do anything.
    # NOTE: a physical three-finger CLICK is also a middle click to libinput, so the KVM
    # forwards a middle button press to the Mac as well - we read the pad, we don't grab it.
    # The double tap has no such side effect (cage leaves tap-to-click off).
    (3, "double-tap"): ("ctrl+alt+shift", "d"),
    # BTT-style TipTap: rest one finger, tap a second one beside it. Each tap of the second
    # finger fires again while the anchor stays down. Left/right is which side the tapping
    # finger landed on. Distinguished from a two-finger tap by the anchor being down first,
    # and from scrolling by the tapping finger being brief and near-motionless.
    # Tab switching: tap right of the anchor to go one way, left to go the other.
    # "super" is sent as Left GUI, which the Mac reads as Command; "alt" is Option.
    (2, "tiptap-right"): ("super+alt", "Right"),
    (2, "tiptap-left"): ("super+alt", "Left"),
    # (3, "click"): ("ctrl+alt+shift", "c"),
    # 4-finger swipes are free - point them at BTT keyboard triggers, e.g.
    # (4, "up"):   ("ctrl+alt+shift", "m"),
}
GESTURES = dict(DEFAULT_GESTURES)   # replaced wholesale when a config file is loaded

# Names used in the YAML file <-> internal (finger count, gesture). Every recognised gesture
# appears here; anything absent from a config file simply never fires.
CONFIG_NAMES = {
    "swipe_3_up": (3, "up"),           "swipe_3_down": (3, "down"),
    "swipe_3_left": (3, "left"),       "swipe_3_right": (3, "right"),
    "swipe_4_up": (4, "up"),           "swipe_4_down": (4, "down"),
    "swipe_4_left": (4, "left"),       "swipe_4_right": (4, "right"),
    "edge_swipe_from_right": (2, "edge-right"),
    "edge_swipe_from_left": (2, "edge-left"),
    "tiptap_left": (2, "tiptap-left"), "tiptap_right": (2, "tiptap-right"),
    "tap_3": (3, "tap"),               "tap_4": (4, "tap"),
    "double_tap_3": (3, "double-tap"), "double_tap_4": (4, "double-tap"),
    "click_3": (3, "click"),           "click_4": (4, "click"),
}
NAME_OF = dict((v, k) for k, v in CONFIG_NAMES.items())

SWIPE_MM = float(os.environ.get("KVM_SWIPE_MM", 18))  # finger travel before a gesture fires
# Apple's bcm5974 is known to report Y inverted vs ordinary touchpads. If --debug shows up and
# down swapped, run with KVM_INVERT_Y=1 (or flip the default here). Same for X, unlikely.
INVERT_Y = os.environ.get("KVM_INVERT_Y", "0") == "1"
INVERT_X = os.environ.get("KVM_INVERT_X", "0") == "1"
EDGE_MM = float(os.environ.get("KVM_EDGE_MM", 6))        # how close to the edge a touch must start
EDGE_SWIPE_MM = float(os.environ.get("KVM_EDGE_SWIPE_MM", 12))  # travel for an edge swipe
TAP_MM = float(os.environ.get("KVM_TAP_MM", 3))        # a tap may wander this far, then it's a swipe
TAP_MS = float(os.environ.get("KVM_TAP_MS", 300))      # fingers must lift within this long
DOUBLE_MS = float(os.environ.get("KVM_DOUBLE_MS", 400))  # gap allowed inside a double tap
ANCHOR_MS = float(os.environ.get("KVM_ANCHOR_MS", 80))   # resting finger must predate the tapper
ANCHOR_DRIFT_MM = float(os.environ.get("KVM_ANCHOR_DRIFT_MM", 5))  # ...and stay roughly put
DOMINANCE = 1.5     # how much the winning axis must beat the other, else ignore as diagonal
COOLDOWN = 0.25     # minimum seconds between gestures (one fire per swipe regardless)
DEVICE_HINT = "bcm5974"   # substring of the touchpad name; --device overrides
DEFAULT_CONFIG = os.path.expanduser("~/.config/kvm-gestures/gestures.yaml")

# --- config file -------------------------------------------------------------
def parse_yaml(path):
    """Flat `name: shortcut` pairs. Uses PyYAML when present, else parses it directly -
    the file is deliberately one level deep so no dependency is needed on a kiosk."""
    text = open(path).read()
    try:
        import yaml
        loaded = yaml.safe_load(text) or {}
        if not isinstance(loaded, dict):
            raise ValueError("expected a mapping of gesture: shortcut")
        return dict((str(k), "" if v is None else str(v)) for k, v in loaded.items())
    except ImportError:
        pass
    out = {}
    for num, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0].rstrip() if not raw.lstrip().startswith("#") else ""
        if not line.strip():
            continue
        if ":" not in line:
            print("%s:%d: ignoring line without a colon: %s" % (path, num, raw.strip()),
                  file=sys.stderr)
            continue
        name, value = line.split(":", 1)
        if name != name.strip():
            print("%s:%d: ignoring indented line (the file is flat): %s"
                  % (path, num, raw.strip()), file=sys.stderr)
            continue
        out[name.strip()] = value.strip().strip('\'"')
    return out


def shortcut_to_combo(value):
    """"super+alt+Left" -> ("super+alt", "Left"). Last segment is the key."""
    parts = [p for p in value.split("+") if p]
    if not parts:
        return None
    return ("+".join(parts[:-1]), parts[-1])


def load_config(path):
    """Replace the gesture table from a config file. Blank value = that gesture is off."""
    entries = parse_yaml(path)
    GESTURES.clear()
    for name, value in entries.items():
        if name not in CONFIG_NAMES:
            print("%s: unknown gesture %r, ignored (known: %s)"
                  % (path, name, ", ".join(sorted(CONFIG_NAMES))), file=sys.stderr)
            continue
        if not value.strip():
            continue                                  # listed but blank = disabled
        combo = shortcut_to_combo(value.strip())
        if combo:
            GESTURES[CONFIG_NAMES[name]] = combo


def describe_gestures():
    return ["  %-24s %s" % (NAME_OF.get(k, str(k)), "+".join(filter(None, v)))
            for k, v in sorted(GESTURES.items(), key=lambda kv: NAME_OF.get(kv[0], ""))]


# --- evdev constants ---------------------------------------------------------
EV_SYN, EV_KEY, EV_ABS = 0x00, 0x01, 0x03
SYN_REPORT = 0
ABS_MT_SLOT, ABS_MT_POSITION_X, ABS_MT_POSITION_Y, ABS_MT_TRACKING_ID = 0x2f, 0x35, 0x36, 0x39
FINGER_BTNS = {0x145: 1, 0x14d: 2, 0x14e: 3, 0x14f: 4, 0x148: 5}  # BTN_TOOL_*TAP
BTN_LEFT = 0x110    # the clickpad's physical button, whatever the finger count
EVENT_FMT, EVENT_SIZE = "llHHi", struct.calcsize("llHHi")


def devices():
    out = []
    for path in sorted(glob.glob("/sys/class/input/event*")):
        try:
            with open(os.path.join(path, "device", "name")) as fh:
                out.append(("/dev/input/" + os.path.basename(path), fh.read().strip()))
        except OSError:
            pass
    return out


def find_device(hint):
    named = devices()
    for node, name in named:
        if hint.lower() in name.lower():
            return node, name
    for node, name in named:                     # fall back to any touchpad
        if "touchpad" in name.lower() or "trackpad" in name.lower():
            return node, name
    return None, None


def axis_info(fd, axis):
    """(min, max, units-per-mm) from EVIOCGABS; resolution 0 if the driver doesn't say."""
    req = (2 << 30) | (24 << 16) | (0x45 << 8) | (0x40 + axis)
    try:
        buf = fcntl.ioctl(fd, req, bytes(24))
        value, minimum, maximum, fuzz, flat, resolution = struct.unpack("6i", buf)
        if resolution <= 0 and maximum > minimum:
            resolution = (maximum - minimum) / 100.0   # guess: assume a ~10cm axis
        return minimum, maximum, float(resolution)
    except OSError:
        return 0, 0, 0.0


# --- key injection -----------------------------------------------------------
# wtype/xdotool are the fallback, not the first choice: the Wayland virtual-keyboard
# protocol carries a keymap of wtype's own making, so a client resolves event.key from it
# but event.code from the physical keycode - Firefox reported code "Escape" for our Up
# arrow, and GL's client maps event.code, so the KVM forwarded Escape. Injecting through
# /dev/uinput instead makes the keys arrive as an ordinary keyboard: the compositor applies
# the real layout, code and key agree, and modifiers arrive as their own key events.

# Linux input-event-codes.h, only what a shortcut can name.
KEY_CODES = {
    "escape": 1, "minus": 12, "equal": 13, "backspace": 14, "tab": 15,
    "bracketleft": 26, "bracketright": 27, "return": 28, "enter": 28,
    "semicolon": 39, "apostrophe": 40, "grave": 41, "backslash": 43,
    "comma": 51, "period": 52, "slash": 53, "space": 57, "capslock": 58,
    "home": 102, "up": 103, "prior": 104, "page_up": 104, "left": 105,
    "right": 106, "end": 107, "down": 108, "next": 109, "page_down": 109,
    "insert": 110, "delete": 111,
}
for _i, _c in enumerate("1234567890"):
    KEY_CODES[_c] = 2 + _i
for _c, _v in zip("qwertyuiop", range(16, 26)):
    KEY_CODES[_c] = _v
for _c, _v in zip("asdfghjkl", range(30, 39)):
    KEY_CODES[_c] = _v
for _c, _v in zip("zxcvbnm", range(44, 51)):
    KEY_CODES[_c] = _v
for _i in range(1, 11):
    KEY_CODES["f%d" % _i] = 58 + _i          # F1..F10 = 59..68
KEY_CODES["f11"], KEY_CODES["f12"] = 87, 88
MOD_CODES = {"ctrl": 29, "control": 29, "shift": 42, "alt": 56, "option": 56,
             "super": 125, "meta": 125, "cmd": 125, "command": 125, "win": 125}

UINPUT_PATH = "/dev/uinput"
UI_SET_EVBIT = (1 << 30) | (4 << 16) | (ord("U") << 8) | 100
UI_SET_KEYBIT = (1 << 30) | (4 << 16) | (ord("U") << 8) | 101
UI_DEV_SETUP = (1 << 30) | (92 << 16) | (ord("U") << 8) | 3
UI_DEV_CREATE = (ord("U") << 8) | 1
UI_DEV_DESTROY = (ord("U") << 8) | 2


class VirtualKeyboard:
    """A real keyboard, as far as the kernel and the compositor are concerned."""

    def __init__(self, fd):
        self.fd = fd

    @classmethod
    def create(cls):
        try:
            fd = os.open(UINPUT_PATH, os.O_WRONLY | os.O_NONBLOCK)
        except OSError as exc:
            return None, "%s: %s" % (UINPUT_PATH, exc.strerror)
        try:
            fcntl.ioctl(fd, UI_SET_EVBIT, EV_KEY)
            for code in set(list(KEY_CODES.values()) + list(MOD_CODES.values())):
                fcntl.ioctl(fd, UI_SET_KEYBIT, code)
            # struct uinput_setup: input_id{bustype,vendor,product,version}, name[80], ff_max
            # bustype USB, arbitrary vendor/product, version 1
            setup = struct.pack("HHHH80sI", 0x03, 0x1209, 0x0001, 1,
                                b"kvm-gestures virtual keyboard", 0)
            fcntl.ioctl(fd, UI_DEV_SETUP, setup)
            fcntl.ioctl(fd, UI_DEV_CREATE)
        except OSError as exc:
            os.close(fd)
            return None, "uinput setup failed: %s" % exc
        time.sleep(0.4)          # let udev/libinput notice the new device before first use
        return cls(fd), None

    def _emit(self, code, value):
        os.write(self.fd, struct.pack(EVENT_FMT, 0, 0, EV_KEY, code, value))
        os.write(self.fd, struct.pack(EVENT_FMT, 0, 0, EV_SYN, SYN_REPORT, 0))

    def send(self, mods, key):
        codes = [MOD_CODES[m.lower()] for m in mods.split("+") if m]
        key_code = KEY_CODES[key.lower()]
        for code in codes:
            self._emit(code, 1)
        self._emit(key_code, 1)
        time.sleep(0.02)
        self._emit(key_code, 0)
        for code in reversed(codes):
            self._emit(code, 0)

    def knows(self, mods, key):
        return (key.lower() in KEY_CODES
                and all(m.lower() in MOD_CODES for m in mods.split("+") if m))

    def close(self):
        try:
            fcntl.ioctl(self.fd, UI_DEV_DESTROY)
        except OSError:
            pass
        os.close(self.fd)


_keyboard = None      # VirtualKeyboard once created; False once we know we cannot

# --- fallback: wtype / xdotool ------------------------------------------------
_backend = (0.0, None)   # (checked_at, ("wayland", env) | ("x11", env) | None)

def session():
    global _backend
    now = time.monotonic()
    if now - _backend[0] < 2.0:
        return _backend[1]
    found = None
    env = dict(os.environ)
    if env.get("WAYLAND_DISPLAY"):
        found = ("wayland", env)
    else:
        xdg = env.get("XDG_RUNTIME_DIR") or "/run/user/%d" % os.getuid()
        socks = [s for s in glob.glob(os.path.join(xdg, "wayland-*")) if not s.endswith(".lock")]
        if socks:
            newest = max(socks, key=os.path.getmtime)
            env = dict(env, XDG_RUNTIME_DIR=xdg, WAYLAND_DISPLAY=os.path.basename(newest))
            found = ("wayland", env)
        elif env.get("DISPLAY"):
            found = ("x11", env)
        elif glob.glob("/tmp/.X11-unix/X*"):
            env = dict(env, DISPLAY=":" + os.path.basename(sorted(glob.glob("/tmp/.X11-unix/X*"))[0])[1:])
            found = ("x11", env)
    _backend = (now, found)
    return found


def send(mods, key):
    if _keyboard and _keyboard.knows(mods, key):
        _keyboard.send(mods, key)
        return "uinput"
    ses = session()
    if not ses:
        print("no wayland or x session found; not sending %s+%s" % (mods, key), file=sys.stderr)
        return "no session"
    kind, env = ses
    mod_list = [m for m in mods.split("+") if m]
    if kind == "wayland":
        wl = {"super": "logo", "meta": "logo", "cmd": "logo"}
        cmd = ["wtype"]
        for m in mod_list:
            cmd += ["-M", wl.get(m, m)]
        cmd += ["-k", key]
        for m in reversed(mod_list):
            cmd += ["-m", wl.get(m, m)]
    else:
        cmd = ["xdotool", "key", "--clearmodifiers", "+".join(mod_list + [key])]
    try:
        done = subprocess.run(cmd, env=env, check=False,
                              stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=2)
    except (OSError, subprocess.TimeoutExpired) as exc:
        print("injection failed (%s): %s" % (cmd[0], exc), file=sys.stderr)
        return "failed"
    if done.returncode != 0:
        print("%s exited %d: %s" % (cmd[0], done.returncode,
                                    (done.stderr or b"").decode("utf-8", "replace").strip()),
              file=sys.stderr)
        return "failed rc=%d" % done.returncode
    return "%s %s" % (kind, env.get("WAYLAND_DISPLAY") or env.get("DISPLAY") or "")


# --- gesture recognition -----------------------------------------------------
class Recognizer:
    """Feed it raw evdev bytes, get (fingers, direction) swipes out.

    One gesture fires at most once; the next needs fingers to lift or the count
    to change. Positions are tracked per axis - a contact whose X has been seen
    but not its Y must not produce a delta on Y (that bug read as a huge 'down').
    """

    def __init__(self, thresh_x, thresh_y, edge_thresh_x=None, x_min=0, x_max=0,
                 edge_units=0, min_fingers=3, clock=time.monotonic):
        self.tx, self.ty = float(thresh_x), float(thresh_y)
        self.etx = float(edge_thresh_x or thresh_x)
        self.x_min, self.x_max, self.edge_units = x_min, x_max, edge_units
        self.min_fingers, self.clock = min_fingers, clock
        self.slot = self.fingers = 0
        self.starts = {}                   # slot -> [x|None, y|None] where the touch landed
        self.last, self.frame = {}, {}     # slot -> [x|None, y|None] ; slot -> [dx, dy]
        self.acc_x = self.acc_y = 0.0
        self.fired, self.ready_at = False, 0.0
        self.path = 0.0            # distance travelled during this contact, for tap vs swipe
        self.peak = 0              # most fingers seen during this contact
        self.landed_at = 0.0       # when the contact began
        self.clicked = False       # physical button went down during this contact
        self.tap_at, self.tap_fingers = 0.0, 0
        self.pending_lift = False
        self.born, self.slot_path, self.anchor_of = {}, {}, {}   # per contact, for TipTap
        self.anchor_units = ANCHOR_DRIFT_MM * (float(thresh_x) / SWIPE_MM if SWIPE_MM else 1.0)
        self.tap_units = TAP_MM * (float(thresh_x) / SWIPE_MM if SWIPE_MM else 1.0)

    def _restart(self):
        self.acc_x = self.acc_y = 0.0
        self.fired = False

    def feed(self, data):
        for off in range(0, len(data) - EVENT_SIZE + 1, EVENT_SIZE):
            _s, _us, etype, code, value = struct.unpack_from(EVENT_FMT, data, off)

            if etype == EV_ABS:
                if code == ABS_MT_SLOT:
                    self.slot = value
                elif code == ABS_MT_TRACKING_ID:
                    if value == -1:
                        tiptap = self._tiptap(self.slot)
                        for d in (self.last, self.starts, self.born, self.slot_path, self.anchor_of):
                            d.pop(self.slot, None)
                        if tiptap:
                            self.clicked = True     # don't let it also read as a two-finger tap
                            yield tiptap
                    else:
                        # a new contact (slots get reused, so reset this one's history)
                        now = self.clock()
                        for d in (self.last, self.starts):
                            d.pop(self.slot, None)
                        others = [sl for sl in self.born if sl != self.slot]
                        self.anchor_of[self.slot] = (
                            others[0], self.born[others[0]], self.slot_path.get(others[0], 0.0)
                        ) if len(others) == 1 else None
                        self.born[self.slot], self.slot_path[self.slot] = now, 0.0
                elif code in (ABS_MT_POSITION_X, ABS_MT_POSITION_Y):
                    idx = 0 if code == ABS_MT_POSITION_X else 1
                    prev = self.last.setdefault(self.slot, [None, None])
                    if prev[idx] is not None:
                        self.frame.setdefault(self.slot, [0.0, 0.0])[idx] += value - prev[idx]
                        self.slot_path[self.slot] = self.slot_path.get(self.slot, 0.0) + abs(value - prev[idx])
                    else:
                        self.starts.setdefault(self.slot, [None, None])[idx] = value
                    prev[idx] = value

            elif etype == EV_KEY and code == BTN_LEFT and value and self.fingers >= 2:
                self.clicked = True
                if (self.fingers, "click") in GESTURES:
                    yield (self.fingers, "click")

            elif etype == EV_KEY and code in FINGER_BTNS:
                if value:
                    if not self.fingers:               # first contact of a new gesture
                        self.path, self.clicked = 0.0, False
                        self.landed_at = self.clock()
                    self.fingers = FINGER_BTNS[code]
                    self.peak = max(self.peak, self.fingers)
                elif FINGER_BTNS[code] == self.fingers:
                    # Lifting one finger of three drops TRIPLETAP and raises DOUBLETAP in the
                    # same frame, so the count is only trustworthy at SYN, not here.
                    self.fingers = 0
                    self.pending_lift = True
                self._restart()            # any change in finger count starts over

            elif etype == EV_SYN and code == SYN_REPORT:
                moving = [d for d in self.frame.values() if d[0] or d[1]]
                if moving:
                    self.path += (abs(sum(d[0] for d in moving) / len(moving))
                                  + abs(sum(d[1] for d in moving) / len(moving)))
                if self.pending_lift:
                    self.pending_lift = False
                    if not self.fingers:               # every finger really is gone
                        tap = self._tap()
                        self.peak = 0
                        if tap:
                            self.frame.clear()
                            yield tap
                            continue
                hit = self._sync()
                self.frame.clear()
                if hit:
                    yield hit

    def _tiptap(self, slot):
        """Contact `slot` just ended - was it a tap against a resting anchor finger?"""
        anchor = self.anchor_of.get(slot)
        if not anchor:
            return None
        anchor_slot, anchor_born, anchor_path_then = anchor
        if anchor_slot not in self.born:                     # anchor lifted first: not a tiptap
            return None
        now = self.clock()
        if (now - self.born.get(slot, now)) * 1000.0 > TAP_MS:
            return None
        if self.slot_path.get(slot, 0.0) > self.tap_units:
            return None
        if (self.born[slot] - anchor_born) * 1000.0 < ANCHOR_MS:   # landed together = plain tap
            return None
        if self.slot_path.get(anchor_slot, 0.0) - anchor_path_then > self.anchor_units:
            return None
        tap_x = (self.starts.get(slot) or [None])[0]
        anchor_x = (self.starts.get(anchor_slot) or [None])[0]
        if tap_x is None or anchor_x is None:
            return None
        return (2, "tiptap-right" if tap_x > anchor_x else "tiptap-left")

    def _tap(self):
        """Called when the last finger lifts: was that a tap, and was it the second one?"""
        now = self.clock()
        if self.clicked or self.peak < 2:
            return None
        if (now - self.landed_at) * 1000.0 > TAP_MS or self.path > self.tap_units:
            return None
        fingers = self.peak
        prev_at, prev_fingers = self.tap_at, self.tap_fingers
        self.tap_at, self.tap_fingers = now, fingers
        if (prev_fingers == fingers and prev_at
                and (now - prev_at) * 1000.0 <= DOUBLE_MS
                and (fingers, "double-tap") in GESTURES):
            self.tap_at = 0.0                      # consumed; a third tap starts over
            return (fingers, "double-tap")
        if (fingers, "tap") in GESTURES and (fingers, "double-tap") not in GESTURES:
            return (fingers, "tap")                # only immediate when no double is mapped
        return None

    def _edge(self):
        """Which edge the touch began at, if any."""
        xs = [v[0] for v in self.starts.values() if v[0] is not None]
        if not xs or self.x_max <= self.x_min:
            return None
        if max(xs) >= self.x_max - self.edge_units:
            return "edge-right"
        if min(xs) <= self.x_min + self.edge_units:
            return "edge-left"
        return None

    def _sync(self):
        if self.fired or self.clock() < self.ready_at:
            return None
        two_finger = self.fingers == 2 and any((2, e) in GESTURES
                                               for e in ("edge-right", "edge-left"))
        if self.fingers < self.min_fingers and not two_finger:
            return None
        moving = [d for d in self.frame.values() if d[0] or d[1]]
        if moving:
            self.acc_x += (-1 if INVERT_X else 1) * sum(d[0] for d in moving) / len(moving)
            self.acc_y += (-1 if INVERT_Y else 1) * sum(d[1] for d in moving) / len(moving)
        tx, ty = (self.etx, self.ty) if self.fingers == 2 else (self.tx, self.ty)
        ax, ay = abs(self.acc_x) / tx, abs(self.acc_y) / ty
        strong, weak = max(ax, ay), min(ax, ay)
        if strong < 1.0:
            return None
        if strong < DOMINANCE * max(weak, 1e-9):
            self._restart()                # diagonal - too ambiguous to name
            return None
        if ax >= ay:
            direction = "right" if self.acc_x > 0 else "left"
        else:
            direction = "down" if self.acc_y > 0 else "up"
        if self.fingers == 2:
            # One decision per gesture: an edge swipe must start at an edge and move inward.
            # Everything else is ordinary two-finger scrolling and is consumed silently.
            self.fired = True
            self.ready_at = self.clock() + COOLDOWN
            edge = self._edge()
            inward = {"edge-right": "left", "edge-left": "right"}.get(edge)
            if not edge or direction != inward:
                return None
            self.acc_x = self.acc_y = 0.0
            return (2, edge)
        hit = (self.fingers, direction)
        self.fired = True
        self.ready_at = self.clock() + COOLDOWN
        self.acc_x = self.acc_y = 0.0
        return hit


def compositor_gone(display, runtime_dir):
    """True once the Wayland socket we were started under stops accepting connections.

    Shell traps can't be relied on here - bash defers them behind the foreground browser,
    so a kiosk killed from another TTY would leave us typing into whatever came next.
    Asking the socket directly is what 'only while cage is running' actually means.
    """
    if not display:
        return False                      # started outside a session; nothing to watch
    path = display if display.startswith("/") else os.path.join(runtime_dir or "", display)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(0.25)
    try:
        sock.connect(path)
        return False
    except OSError:
        return True
    finally:
        sock.close()


_lock_handle = None


def single_instance():
    """Hold an exclusive lock so a second daemon can't double every keystroke."""
    global _lock_handle
    path = os.path.join(os.environ.get("XDG_RUNTIME_DIR") or "/tmp", "kvm-gestures.lock")
    _lock_handle = open(path, "w")
    try:
        fcntl.flock(_lock_handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        sys.exit("another kvm-gestures already holds %s - not starting a second one "
                 "(use --debug, which does not take the lock)." % path)
    _lock_handle.write("%d\n" % os.getpid())
    _lock_handle.flush()


def _shutdown():
    global _keyboard
    if _keyboard:
        _keyboard.close()
        _keyboard = None


def run(node, name, debug):
    try:
        fd = os.open(node, os.O_RDONLY)
    except PermissionError:
        sys.exit("cannot read %s - add yourself to the 'kvminput' group "
                 "(sudo gpasswd -a $USER kvminput) and log in again. If the node is "
                 "still root-owned, the udev rule did not apply: the group must exist "
                 "before the rules load. See README in ~/.config/kvm-gestures/." % node)
    x_min, x_max, res_x = axis_info(fd, ABS_MT_POSITION_X)
    _, _, res_y = axis_info(fd, ABS_MT_POSITION_Y)
    res_x = res_x or 1.0
    res_y = res_y or res_x
    rec = Recognizer(SWIPE_MM * res_x, SWIPE_MM * res_y,
                     edge_thresh_x=EDGE_SWIPE_MM * res_x,
                     x_min=x_min, x_max=x_max, edge_units=EDGE_MM * res_x)
    print("watching %s (%s); x %d..%d, %.0f units/mm x, %.0f/mm y; swipe %gmm, "
          "edge zone %gmm (%.0f units)%s"
          % (name, node, x_min, x_max, res_x, res_y, SWIPE_MM, EDGE_MM, EDGE_MM * res_x,
             "; debug, nothing is sent" if debug else ""))
    sys.stdout.flush()
    global _keyboard
    _keyboard, why_not = VirtualKeyboard.create()
    if _keyboard:
        print("injecting via: uinput - keys arrive as a real keyboard, code and key agree")
    else:
        ses = session()
        print("injecting via: %s  (FALLBACK)"
              % ("%s %s" % (ses[0], ses[1].get("WAYLAND_DISPLAY") or ses[1].get("DISPLAY"))
                 if ses else "NOTHING FOUND"))
        print("  no uinput: %s" % why_not)
        print("  wtype sends its own keymap, so clients read event.code from the physical")
        print("  keycode and get the WRONG key (GL forwards event.code, so shortcuts arrive")
        print("  as Escape). To fix, give the kvminput group access to /dev/uinput - see")
        print("  README in ~/.config/kvm-gestures/. Gestures are recognised either way.")
    sys.stdout.flush()
    parent = os.getppid()
    watch_display = os.environ.get("WAYLAND_DISPLAY")
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR")
    while True:
        ready, _, _ = select.select([fd], [], [], 2.0)
        if not ready:
            # Nothing to read: use the idle tick to check we are still under the session
            # that started us. Orphaned (cage gone, launcher dead) means quit, so we never
            # type into whatever owns the screen next.
            if os.getppid() != parent:
                print("launcher exited; stopping")
                return _shutdown()
            if compositor_gone(watch_display, runtime_dir):
                print("compositor %s is gone; stopping" % watch_display)
                return _shutdown()
            continue
        for fingers, direction in rec.feed(os.read(fd, EVENT_SIZE * 64)):
            combo = GESTURES.get((fingers, direction))
            name = NAME_OF.get((fingers, direction), "%d %s" % (fingers, direction))
            if debug:
                print("%-24s -> %s" % (name, "+".join(filter(None, combo)) if combo else "(unmapped)"))
            elif combo:
                via = send(*combo)
                print("%-24s -> %-22s via %s" % (name, "+".join(filter(None, combo)), via))
            else:
                print("%-24s -> (unmapped)" % name)
            sys.stdout.flush()


# --- self-test ---------------------------------------------------------------
def _ev(etype, code, value):
    return struct.pack(EVENT_FMT, 0, 0, etype, code, value)


X_MIN, X_MAX, RES = 0, 9500, 95.0          # a plausible bcm5974 geometry


def _swipe(fingers, x0, y0, step_x, step_y, frames, spacing=800):
    """Fingers land at x0 (spaced along x), then slide together."""
    btn = {2: 0x14d, 3: 0x14e, 4: 0x14f}[fingers]
    slots = list(range(fingers))
    out = b""
    for i, sl in enumerate(slots):
        out += _ev(EV_ABS, ABS_MT_SLOT, sl) + _ev(EV_ABS, ABS_MT_TRACKING_ID, 100 + sl)
        out += _ev(EV_ABS, ABS_MT_POSITION_X, x0 + i * spacing)
        out += _ev(EV_ABS, ABS_MT_POSITION_Y, y0)
    out += _ev(EV_KEY, btn, 1) + _ev(EV_SYN, SYN_REPORT, 0)
    for f in range(1, frames + 1):
        for i, sl in enumerate(slots):
            out += _ev(EV_ABS, ABS_MT_SLOT, sl)
            out += _ev(EV_ABS, ABS_MT_POSITION_X, x0 + i * spacing + step_x * f)
            out += _ev(EV_ABS, ABS_MT_POSITION_Y, y0 + step_y * f)
        out += _ev(EV_SYN, SYN_REPORT, 0)
    return out


def _fresh(clock=lambda: 0.0):
    return Recognizer(SWIPE_MM * RES, SWIPE_MM * RES,
                      edge_thresh_x=EDGE_SWIPE_MM * RES, x_min=X_MIN, x_max=X_MAX,
                      edge_units=EDGE_MM * RES, clock=clock)


_TOOL = {2: 0x14d, 3: 0x14e, 4: 0x14f}


def _land(fingers, x=3000, y=3000, spacing=800):
    out = b""
    for i in range(fingers):
        out += _ev(EV_ABS, ABS_MT_SLOT, i) + _ev(EV_ABS, ABS_MT_TRACKING_ID, 100 + i)
        out += _ev(EV_ABS, ABS_MT_POSITION_X, x + i * spacing) + _ev(EV_ABS, ABS_MT_POSITION_Y, y)
    return out + _ev(EV_KEY, _TOOL[fingers], 1) + _ev(EV_SYN, SYN_REPORT, 0)


def _move(fingers, x=3000, y=3000, dx=0, dy=0, spacing=800):
    out = b""
    for i in range(fingers):
        out += _ev(EV_ABS, ABS_MT_SLOT, i)
        out += _ev(EV_ABS, ABS_MT_POSITION_X, x + i * spacing + dx)
        out += _ev(EV_ABS, ABS_MT_POSITION_Y, y + dy)
    return out + _ev(EV_SYN, SYN_REPORT, 0)


def _lift(fingers):
    out = b""
    for i in range(fingers):
        out += _ev(EV_ABS, ABS_MT_SLOT, i) + _ev(EV_ABS, ABS_MT_TRACKING_ID, -1)
    return out + _ev(EV_KEY, _TOOL[fingers], 0) + _ev(EV_SYN, SYN_REPORT, 0)


def _click(fingers):
    return _ev(EV_KEY, BTN_LEFT, 1) + _ev(EV_SYN, SYN_REPORT, 0)


_BTN_FOR = {1: 0x145, 2: 0x14d, 3: 0x14e, 4: 0x14f}


def _tool(was, now):
    out = b""
    if was:
        out += _ev(EV_KEY, _BTN_FOR[was], 0)
    if now:
        out += _ev(EV_KEY, _BTN_FOR[now], 1)
    return out


def _down(slot, x, y, was, now):
    return (_ev(EV_ABS, ABS_MT_SLOT, slot) + _ev(EV_ABS, ABS_MT_TRACKING_ID, 500 + slot)
            + _ev(EV_ABS, ABS_MT_POSITION_X, x) + _ev(EV_ABS, ABS_MT_POSITION_Y, y)
            + _tool(was, now) + _ev(EV_SYN, SYN_REPORT, 0))


def _up(slot, was, now):
    return (_ev(EV_ABS, ABS_MT_SLOT, slot) + _ev(EV_ABS, ABS_MT_TRACKING_ID, -1)
            + _tool(was, now) + _ev(EV_SYN, SYN_REPORT, 0))


def _drag(slot, x, y):
    return (_ev(EV_ABS, ABS_MT_SLOT, slot) + _ev(EV_ABS, ABS_MT_POSITION_X, x)
            + _ev(EV_ABS, ABS_MT_POSITION_Y, y) + _ev(EV_SYN, SYN_REPORT, 0))


def _tap_seq(rec, t, taps, gap_ms=200, hold_ms=80, drift=0, fingers=3, click=False):
    """Play `taps` taps through rec on fake clock t, returning everything it emitted."""
    hits = []
    for n in range(taps):
        hits += list(rec.feed(_land(fingers)))
        if click:
            hits += list(rec.feed(_click(fingers)))
        if drift:
            hits += list(rec.feed(_move(fingers, dx=drift)))
        t[0] += hold_ms / 1000.0
        hits += list(rec.feed(_lift(fingers)))
        if n + 1 < taps:
            t[0] += gap_ms / 1000.0
    return hits


def selftest():
    edge_x = X_MAX - int(EDGE_MM * RES / 2)       # a touch landing inside the right edge zone
    mid_x = X_MAX // 2
    cases = [
        # label            events                                            expected
        ("3 up",     _swipe(3, 3000, 3000, 0, -60, 40),                      [(3, "up")]),
        ("3 down",   _swipe(3, 3000, 3000, 0, 60, 40),                       [(3, "down")]),
        ("3 left",   _swipe(3, 3000, 3000, -60, 0, 40),                      [(3, "left")]),
        ("3 right",  _swipe(3, 3000, 3000, 60, 0, 40),                       [(3, "right")]),
        ("3 still",  _swipe(3, 3000, 3000, 0, 0, 5),                         []),
        ("3 short",  _swipe(3, 3000, 3000, 0, -60, int(SWIPE_MM * RES // 60) - 2), []),
        # the new ones: two fingers are a gesture ONLY from an edge, moving inward
        ("2 edge-r inward",  _swipe(2, edge_x, 3000, -60, 0, 40, spacing=-400), [(2, "edge-right")]),
        ("2 edge-r outward", _swipe(2, edge_x, 3000, 60, 0, 40, spacing=-400),  []),
        ("2 mid scroll",     _swipe(2, mid_x, 3000, -60, 0, 40),               []),
        ("2 mid vertical",   _swipe(2, mid_x, 3000, 0, -60, 40),               []),
        ("2 edge-r vertical",_swipe(2, edge_x, 3000, 0, -60, 40, spacing=-400), []),
    ]
    fails = 0
    tap_cases = []
    def tap_case(label, expect, **kw):
        t = [0.0]
        rec = _fresh(clock=lambda: t[0])
        tap_cases.append((label, _tap_seq(rec, t, **kw), expect))

    tap_case("3 double tap", [(3, "double-tap")], taps=2)
    tap_case("3 single tap", [], taps=1)
    tap_case("3 taps too slow", [], taps=2, gap_ms=DOUBLE_MS + 200)
    tap_case("3 tap held too long", [], taps=2, hold_ms=TAP_MS + 100)
    tap_case("3 tap that drifts", [], taps=2, drift=int(TAP_MM * RES) + 200)
    tap_case("3 click (unmapped)", [], taps=1, click=True)
    GESTURES[(3, "click")] = ("ctrl+alt+shift", "c")
    tap_case("3 click (mapped)", [(3, "click")], taps=1, click=True)
    # two click-cycles are two clicks and must NOT also read as a double tap
    tap_case("clicks are not taps", [(3, "click"), (3, "click")], taps=2, click=True)
    del GESTURES[(3, "click")]

    def tiptap_case(label, expect, tap_x=4000, taps=1, hold_ms=80, anchor_gap_ms=150,
                    tap_drift=0, anchor_drift=0, anchor_lifts_first=False):
        t = [0.0]
        rec = _fresh(clock=lambda: t[0])
        hits = list(rec.feed(_down(0, 3000, 3000, 0, 1)))          # anchor rests
        for n in range(taps):
            t[0] += anchor_gap_ms / 1000.0
            hits += list(rec.feed(_down(1, tap_x, 3000, 1, 2)))    # second finger taps
            if tap_drift:
                hits += list(rec.feed(_drag(1, tap_x + tap_drift, 3000)))
            if anchor_drift:
                hits += list(rec.feed(_drag(0, 3000 + anchor_drift, 3000)))
            t[0] += hold_ms / 1000.0
            if anchor_lifts_first:
                hits += list(rec.feed(_up(0, 2, 1)))
            hits += list(rec.feed(_up(1, 2, 1) if not anchor_lifts_first else _up(1, 1, 0)))
        tap_cases.append((label, hits, expect))

    tiptap_case("tiptap right", [(2, "tiptap-right")])
    tiptap_case("tiptap left", [(2, "tiptap-left")], tap_x=2000)
    tiptap_case("tiptap repeats", [(2, "tiptap-right")] * 3, taps=3)
    tiptap_case("tiptap held too long", [], hold_ms=TAP_MS + 100)
    tiptap_case("tiptap that drifts", [], tap_drift=int(TAP_MM * RES) + 200)
    tiptap_case("anchor drifts away", [], anchor_drift=int(ANCHOR_DRIFT_MM * RES) + 200)
    tiptap_case("anchor lifts first", [], anchor_lifts_first=True)
    tiptap_case("landed together", [], anchor_gap_ms=ANCHOR_MS - 40)

    for label, events, expect in cases:
        hits = list(_fresh().feed(events))
        ok = hits == expect
        fails += not ok
        print("%-20s %-22s %s" % (label, hits or "-", "ok" if ok else "FAIL, wanted %s" % (expect or "-",)))
    for label, hits, expect in tap_cases:
        ok = hits == expect
        fails += not ok
        print("%-20s %-22s %s" % (label, hits or "-", "ok" if ok else "FAIL, wanted %s" % (expect or "-",)))
    print("edge zone %.0f units of %d..%d; swipe %gmm, edge swipe %gmm"
          % (EDGE_MM * RES, X_MIN, X_MAX, SWIPE_MM, EDGE_SWIPE_MM))
    return 1 if fails else 0


def main():
    args = sys.argv[1:]
    if "--selftest" in args:
        sys.exit(selftest())
    if "--list" in args:
        for node, name in devices():
            print("%-20s %s" % (node, name))
        return
    hint = DEVICE_HINT
    if "--device" in args:
        hint = args[args.index("--device") + 1]
    config = None
    if "--config" in args:
        config = args[args.index("--config") + 1]
        if not os.path.exists(config):
            sys.exit("no such config file: %s" % config)
    elif os.environ.get("KVM_GESTURES_CONFIG"):
        config = os.environ["KVM_GESTURES_CONFIG"]
    elif os.path.exists(DEFAULT_CONFIG):
        config = DEFAULT_CONFIG
    if config:
        load_config(config)
    print("gestures from %s:" % (config or "built-in defaults"))
    print("\n".join(describe_gestures()) or "  (none enabled)")
    if "--show" in args:
        return
    node, name = find_device(hint)
    if not node:
        sys.exit("no touchpad matching %r; try --list" % hint)
    debug = "--debug" in args
    if not debug:
        single_instance()
    run(node, name, debug)


if __name__ == "__main__":
    main()
