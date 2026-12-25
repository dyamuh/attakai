#!/bin/bash

echo installing base dev tools
sudo pacman -S --needed --noconfirm base-devel git zsh hyprland kitty rofi waybar swaync qt5-wayland qt6-wayland xorg-xwayland xdg-desktop-portal-hyprland hyprlock hypridle pipewire pipewire-pulse wireplumber jdk17-openjdk polkit-kde-agent exa awww flameshot brightnessctl pavucontrol dolphin ttf-jetbrains-mono-nerd fastfetch flameshot awww-daemon pavucontrol

echo installing fonts
pacman -S --noconfirm noto-fonts noto-fonts-cjk noto-fonts-emoji noto-fonts-extra

echo installing yay
git clone https://aur.archlinux.org/yay.git
cd yay
makepkg -si --noconfirm
cd ..
rm -rf yay

echo installing system dependencies
yay -S --noconfirm swayimg 

echo installing zsh dependencies
sh -c "$(curl -fsSL https://raw.githubusercontent.com/ohmyzsh/ohmyzsh/master/tools/install.sh)" "" --unattended
git clone --depth=1 https://github.com/romkatv/powerlevel10k.git "${ZSH_CUSTOM:-$HOME/.oh-my-zsh/custom}/themes/powerlevel10k"
cp dotfiles/.p10k.zsh ~/.p10k.zsh
cp dotfiles/.zshrc ~/.zshrc

echo installing configurations
mkdir -p ~/.config
cp -r dotfiles/.config/gtk-3.0 ~/.config/
cp -r dotfiles/.config/gtk-4.0 ~/.config/
cp -r dotfiles/.config/xsettingsd ~/.config/
cp -r dotfiles/.config/hypr ~/.config/
cp -r dotfiles/.config/kitty ~/.config/
cp -r dotfiles/.config/neofetch ~/.config/
cp -r dotfiles/.config/rofi ~/.config/
cp -r dotfiles/.config/wallpapers ~/.config/
cp -r dotfiles/.config/waybar ~/.config/
chmod +x ~/.config/hypr/scripts/themeswitcher.sh ~/.config/waybar/scripts/launch.sh ~/.config/rofi/launchers.sh ~/.config/waybar/scripts/fan-mode.sh ~/.config/waybar/scripts/player-pill.sh ~/.config/waybar/scripts/player-overlay.py ~/.config/waybar/scripts/launch-player-overlay.sh

chsh -s $(which zsh)

echo ""
echo "installation complete! logout and go to hyprland."
echo "the wallpaper is not yet set correctly."
echo "please run super+t and change the theme to anything you want once in hyprland to configure wallpaper correctly"
echo ""


