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
sudo ln -s -f $HOME/linuxStuff/etc/udev/rules.d/99-kvm-gestures.rules /etc/udev/rules.d/99-kvm-gestures.rules
sudo ln -s -f $HOME/linuxStuff/etc/modules-load.d/uinput.conf /etc/modules-load.d/uinput.conf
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

# Both should read "kvminput". If either says root or input, the rules did not
# apply - check the group existed before udevadm trigger ran.
echo -e "\nResulting permissions"
ls -l /dev/uinput
for dev in /sys/class/input/event*; do
    name=$(cat $dev/device/name 2>/dev/null)
    case "$name" in *bcm5974*) ls -l /dev/input/$(basename $dev);; esac
done
