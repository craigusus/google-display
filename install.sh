#!/bin/bash
# Sets up a Raspberry Pi as a Google Display frame that starts when it's switched on.
#   sudo bash install.sh            install or update
#   sudo bash install.sh --remove   undo (keeps photos, settings and packages)
set -euo pipefail

SERVICE=/etc/systemd/system/google-display.service
DNS=/etc/NetworkManager/dnsmasq-shared.d/google-display.conf
RULE=/etc/polkit-1/rules.d/50-google-display.rules
DATA=/var/lib/google-display

fail() { echo "Error: $*" >&2; exit 1; }
[ "$(id -u)" = 0 ] || fail "run this with sudo: sudo bash install.sh"

if [ "${1:-}" = "--remove" ]; then
    systemctl disable --now google-display.service 2>/dev/null || true
    rm -f "$SERVICE" "$DNS" "$RULE"
    systemctl daemon-reload
    systemctl enable getty@tty1.service
    if [ -e "$DATA/desktop-was-on" ]; then
        rm -f "$DATA/desktop-was-on"
        systemctl set-default graphical.target
        echo "The Raspberry Pi desktop will be back after a restart."
    fi
    echo "Removed. Photos and settings are still in $DATA."
    exit 0
fi

USER_NAME=${SUDO_USER:-}
if [ -z "$USER_NAME" ] || [ "$USER_NAME" = root ]; then
    fail "run this with sudo from your normal account, not as root"
fi
[[ "$USER_NAME" =~ ^[a-z_][a-z0-9_-]*$ ]] || fail "unexpected user name: $USER_NAME"
APP=$(cd "$(dirname "$0")" && pwd)
[[ "$APP" =~ [[:space:]%\"\\] ]] && fail "move this folder somewhere without spaces in its path"
command -v nmcli >/dev/null || fail "NetworkManager is missing. Use a current Raspberry Pi OS."
# shellcheck disable=SC1091
. /etc/os-release
[ "${VERSION_CODENAME:-}" = trixie ] || echo "Note: made for Raspberry Pi OS 'trixie'; this is '${VERSION_CODENAME:-unknown}'."

echo "Installing packages..."
apt-get update
apt-get install -y --no-install-recommends \
    python3-sdl2 python3-av python3-pil python3-qrcode \
    libgl1-mesa-dri libgles2 libegl1 libgbm1 \
    dnsmasq-base nftables polkitd avahi-daemon

# WiFi stays switched off until the Pi knows which country's rules to follow.
if command -v raspi-config >/dev/null; then
    COUNTRY=$(raspi-config nonint get_wifi_country 2>/dev/null || true)
    if [ -z "$COUNTRY" ]; then
        read -r -p "Two-letter WiFi country code [GB]: " COUNTRY || true
        COUNTRY=${COUNTRY:-GB}
        [[ "$COUNTRY" =~ ^[A-Za-z]{2}$ ]] || fail "not a two-letter country code: $COUNTRY"
        raspi-config nonint do_wifi_country "${COUNTRY^^}"
    fi
    echo "WiFi country: ${COUNTRY^^}"
fi

install -d -o "$USER_NAME" -g "$(id -gn "$USER_NAME")" -m 700 "$DATA"

# On the setup hotspot only, every web address leads to the frame's setup page.
install -d /etc/NetworkManager/dnsmasq-shared.d
echo "address=/#/10.42.0.1" > "$DNS"

# Let the slideshow manage WiFi without running as root.
install -d /etc/polkit-1/rules.d
cat > "$RULE" <<EOF
polkit.addRule(function(action, subject) {
    if (subject.user == "$USER_NAME" &&
        action.id.indexOf("org.freedesktop.NetworkManager.") == 0) {
        return polkit.Result.YES;
    }
});
EOF
chmod 644 "$RULE" "$DNS"

cat > "$SERVICE" <<EOF
[Unit]
Description=Google Display photo frame
After=NetworkManager.service systemd-user-sessions.service plymouth-quit.service
Wants=NetworkManager.service

[Service]
User=$USER_NAME
SupplementaryGroups=video render input
WorkingDirectory=$APP
Environment=SDL_VIDEODRIVER=kmsdrm PYTHONUNBUFFERED=1
ExecStart=/usr/bin/python3 $APP/frame.py --fullscreen --lan --wifi --port 80 --data $DATA
AmbientCapabilities=CAP_NET_BIND_SERVICE
NoNewPrivileges=yes
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

systemctl disable --now getty@tty1.service 2>/dev/null || true   # the frame uses this screen
systemctl daemon-reload
systemctl enable google-display.service

# Only one program can control the screen, so the desktop has to stay off.
if [ "$(systemctl get-default)" = graphical.target ]; then
    echo "Turning off the Raspberry Pi desktop, because the frame needs the screen."
    echo "(To bring it back: sudo bash install.sh --remove)"
    touch "$DATA/desktop-was-on"
    systemctl set-default multi-user.target
fi
if systemctl is-active --quiet display-manager.service; then
    echo "Closing the desktop now. If this window closes too, that's expected."
    # Run separately, so it finishes even if this terminal is part of the desktop.
    systemd-run --quiet --collect /bin/sh -c \
        'systemctl stop display-manager.service; systemctl restart google-display.service'
else
    systemctl restart google-display.service
fi

echo "Checking that it started..."
STARTED=no
for _ in $(seq 30); do
    sleep 2
    ID=$(systemctl show -p InvocationID --value google-display.service)
    if [ -n "$ID" ] && journalctl -q "_SYSTEMD_INVOCATION_ID=$ID" -o cat | grep "^Settings page:" >/dev/null; then
        STARTED=yes
        break
    fi
done
echo
if [ "$STARTED" = yes ]; then
    echo "Done. The slideshow is running, and will start with the Pi."
    echo "Settings: http://$(hostname).local"
else
    echo "Installed, but the slideshow hasn't started yet. Its last messages were:"
    journalctl -q -u google-display -n 8 -o cat
    exit 1
fi
