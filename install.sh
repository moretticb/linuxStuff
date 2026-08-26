#!/bin/bash

echo -e "\nCreating directory for i3blocks config file"
mkdir -p $HOME/.config/i3blocks

echo "Linking i3blocks config file"
ln -s -f $HOME/linuxStuff/.config/i3blocks/config $HOME/.config/i3blocks/config


echo -e "\nCreating directory for i3 config file"
mkdir -p $HOME/.config/i3

echo "Linking i3 config file"
ln -s -f $HOME/linuxStuff/.config/i3/config $HOME/.config/i3/config

echo -e "\nCreating directory for alacritty config file"
mkdir -p $HOME/.config/alacritty

echo "Linking alacritty config file"
ln -s -f $HOME/linuxStuff/.config/alacritty/alacritty.yml $HOME/.config/alacritty/alacritty.yml

echo -e "\nLinking USPNet vpn connection script"
sudo ln -s -f $HOME/linuxStuff/mytools/vpn.sh /bin/vpn

echo -e "\nLinking btdevices tool"
sudo ln -s -f $HOME/linuxStuff/mytools/btdevices.sh /bin/btdevices

echo -e "\nLinking troubleshooting tool"
sudo ln -s -f $HOME/linuxStuff/mytools/troubleshooting.sh /bin/troubleshooting

echo -e "\nLinking weather tool"
sudo ln -s -f $HOME/linuxStuff/mytools/weather.sh /bin/weather



#criar pasta screenshots
echo -e "\nCreating screenshots folder"
mkdir -p $HOME/.screenshots


echo -e "\nLinking config files"

echo -e "\ngitconfig"
ln -s -f $HOME/linuxStuff/.gitconfig $HOME/.gitconfig

echo -e "\nvimrc"
ln -s -f $HOME/linuxStuff/.vimrc $HOME/.vimrc

echo -e "\npythonrc"
ln -s -f $HOME/linuxStuff/.pythonrc $HOME/.pythonrc

echo -e "\nbashrc"
ln -s -f $HOME/linuxStuff/.bashrc $HOME/.bashrc

echo -e "\nbash_profile"
ln -s -f $HOME/linuxStuff/.bash_profile $HOME/.bash_profile

echo -e "\nxinitrc"
ln -s -f $HOME/linuxStuff/.xinitrc $HOME/.xinitrc

echo -e "\nXmodmap"
ln -s -f $HOME/linuxStuff/.Xmodmap $HOME/.Xmodmap


# --- GLKVM kiosk + trackpad gestures (mac branch: kneecap thin client) ---------
# glkvm.sh looks for the gesture daemon at $HOME/kvm-gestures.py, so both land in
# $HOME rather than /bin. The gesture table is edited in place, hence the symlink.

echo -e "\nLinking GLKVM kiosk launcher"
ln -s -f $HOME/linuxStuff/mytools/glkvm.sh $HOME/glkvm.sh

echo -e "\nLinking KVM gesture daemon"
ln -s -f $HOME/linuxStuff/mytools/kvm-gestures.py $HOME/kvm-gestures.py

echo -e "\nLinking gesture config"
mkdir -p $HOME/.config/kvm-gestures
for f in gestures.yaml template.yaml README NOTES.md; do
    ln -s -f $HOME/linuxStuff/.config/kvm-gestures/$f $HOME/.config/kvm-gestures/$f
done

# Gestures inject keys through /dev/uinput. Without this the daemon falls back to
# wtype, whose synthetic keymap makes event.code wrong - GL's client forwards
# event.code, so every gesture arrives at the target as Escape.
echo -e "\nInstalling uinput rule and module"
sudo ln -s -f $HOME/linuxStuff/etc/udev/rules.d/99-uinput.rules /etc/udev/rules.d/99-uinput.rules
sudo ln -s -f $HOME/linuxStuff/etc/modules-load.d/uinput.conf /etc/modules-load.d/uinput.conf
sudo modprobe uinput
sudo udevadm control --reload-rules
sudo udevadm trigger --name-match=uinput

# The daemon reads /dev/input/event* directly and writes /dev/uinput; both are
# group input. Re-login (or newgrp input) for this to take effect.
echo -e "\nAdding $USER to the input group"
sudo usermod -aG input $USER
