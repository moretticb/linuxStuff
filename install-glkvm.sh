#!/bin/bash
# GLKVM thin-client kiosk + trackpad gestures.
#
# Kept out of install.sh on purpose: this is only for the machine that acts as the
# KVM terminal. It creates a group, installs udev rules and loads a kernel module,
# none of which a general Linux setup has any reason to want.
#
#   ./install-glkvm.sh
#
# What it sets up, and the reasoning behind the permissions, is in
# .config/kvm-gestures/README.

# Every path below is $HOME-relative, and the script calls sudo on the few lines that
# actually need root. Run under sudo, $HOME becomes /root, every source path misses -
# and the unconditional rm -f under /etc still fires, leaving the system with neither
# the old files nor the new ones.
if [ "$(id -u)" -eq 0 ]; then
    echo "Run this as your normal user, without sudo - it calls sudo where it needs to." >&2
    exit 1
fi

echo -e "\nLinking GLKVM kiosk launcher"
ln -s -f $HOME/linuxStuff/mytools/glkvm.sh $HOME/glkvm.sh

echo -e "\nLinking KVM gesture daemon"
ln -s -f $HOME/linuxStuff/mytools/kvm-gestures.py $HOME/kvm-gestures.py

echo -e "\nLinking gesture config"
mkdir -p $HOME/.config/kvm-gestures
for f in gestures.yaml template.yaml README NOTES.md; do
    ln -s -f $HOME/linuxStuff/.config/kvm-gestures/$f $HOME/.config/kvm-gestures/$f
done

# Gestures inject keys through /dev/uinput. Without it the daemon falls back to
# wtype, whose synthetic keymap makes event.code wrong - GL's client forwards
# event.code, so every gesture arrives at the target as Escape.
#
# The daemon needs two things and no more: read on the touchpad node, write on
# /dev/uinput. A dedicated group grants exactly that. The blanket `input` group
# would also grant read on every keyboard node - free keylogging for anything
# running as $USER - so it is created here and dropped below.
#
# Order matters: udev resolves GROUP= when it loads the rules and silently ignores
# a group that does not exist yet, leaving the nodes root-owned. Group first.
echo -e "\nCreating the kvminput group"
getent group kvminput >/dev/null || sudo groupadd -r kvminput

echo -e "\nInstalling udev rules and uinput module"
sudo rm -f /etc/udev/rules.d/99-uinput.rules   # superseded by 99-kvm-gestures.rules
# COPIED, not symlinked. /etc is on the root filesystem; $HOME need not be. When
# /home is its own mount it lands seconds AFTER systemd-udevd loads its rules and
# systemd-modules-load runs, so a symlink pointing into $HOME is still dangling at
# that moment and both files are silently skipped - the nodes stay root-owned. That
# fails in the least visible way possible: everything below works, because the
# reload/trigger here run with /home mounted, and it breaks again on the next boot.
# Editing the originals means re-running this script to push the copies out.
#
# The rm -f is not conditional on the install succeeding, so read the sources first:
# an unreadable one used to take out the installed copy and put nothing back.
rules_src=$HOME/linuxStuff/etc/udev/rules.d/99-kvm-gestures.rules
uinput_src=$HOME/linuxStuff/etc/modules-load.d/uinput.conf
for src in "$rules_src" "$uinput_src"; do
    if [ ! -r "$src" ]; then
        echo "  !! $src is missing or unreadable; leaving /etc alone" >&2
        exit 1
    fi
done
sudo rm -f /etc/udev/rules.d/99-kvm-gestures.rules /etc/modules-load.d/uinput.conf
sudo install -m 644 -o root -g root "$rules_src"  /etc/udev/rules.d/99-kvm-gestures.rules
sudo install -m 644 -o root -g root "$uinput_src" /etc/modules-load.d/uinput.conf
sudo modprobe uinput
sudo udevadm control --reload-rules
sudo udevadm trigger --name-match=uinput
sudo udevadm trigger --subsystem-match=input

echo -e "\nMoving $USER into kvminput"
sudo gpasswd -a $USER kvminput
if id -nG $USER | tr ' ' '\n' | grep -qx input; then
    echo "  dropping $USER from the blanket input group (keyboard nodes stay unreadable)"
    sudo gpasswd -d $USER input
fi
echo "  re-login, or 'newgrp kvminput', for the new membership to take effect"

# Both nodes must read "kvminput". Printing them is necessary but NOT sufficient:
# everything above ran with /home mounted, so a rule symlinked into $HOME would
# look perfect right here and still be skipped at the next boot. So also assert
# the two installed files are real files - that is the half a reboot tests.
echo -e "\nResulting permissions"
ok=1

check_group() {          # $1 = node, $2 = how to name it in a complaint
    ls -l "$1" 2>/dev/null || { echo "  !! $2 ($1) does not exist"; ok=0; return; }
    grp=$(stat -c %G "$1" 2>/dev/null)
    if [ "$grp" != kvminput ]; then
        echo "  !! $2 is group '$grp', expected kvminput"
        ok=0
    fi
}

check_group /dev/uinput "/dev/uinput"
for dev in /sys/class/input/event*; do
    name=$(cat $dev/device/name 2>/dev/null)
    case "$name" in *bcm5974*) check_group /dev/input/$(basename $dev) "the touchpad node";; esac
done

for f in /etc/udev/rules.d/99-kvm-gestures.rules /etc/modules-load.d/uinput.conf; do
    if [ -L "$f" ]; then
        echo "  !! $f is a symlink; it will dangle at boot unless its target is on /"
        ok=0
    elif [ ! -f "$f" ]; then
        echo "  !! $f is missing"
        ok=0
    fi
done

if [ $ok -eq 1 ]; then
    echo -e "\nPermissions are right and the installed files are real - this survives a reboot."
else
    echo -e "\nSomething above is wrong, so the daemon will exit at startup."
    echo "Two causes account for nearly all of it:"
    echo "  - the kvminput group did not exist when the rules loaded (udev resolves"
    echo "    GROUP= at load time and silently ignores a group it does not know), or"
    echo "  - a file under /etc is a symlink into a filesystem that mounts after udev."
    exit 1
fi
