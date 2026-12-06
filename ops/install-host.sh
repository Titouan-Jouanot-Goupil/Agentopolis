#!/bin/sh
# Agentopolis host setup. Run as root, once; safe to run again (done steps are skipped).
#   ./ops/install-host.sh [--disable-root-docker] [--no-auto-reboot] [--no-swap]
# It does exactly the 8 steps of PLAN.md, "Deploying on the VM", and nothing else.
# nginx is left to you: see ops/nginx/city.location.conf.
set -eu

DISABLE_ROOT_DOCKER=0 AUTO_REBOOT=true SWAP=1
for arg in "$@"; do
  case "$arg" in
    --disable-root-docker) DISABLE_ROOT_DOCKER=1 ;;
    --no-auto-reboot) AUTO_REBOOT=false ;;
    --no-swap) SWAP=0 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done
[ "$(id -u)" -eq 0 ] || { echo "run as root" >&2; exit 1; }
APP="$(cd "$(dirname "$0")/.." && pwd)"
step() { printf '\n== %s\n' "$*"; }

step "1. Docker Engine, Compose and rootless extras"
if ! dpkg -s docker-ce-rootless-extras >/dev/null 2>&1; then
  apt-get update
  apt-get install -y ca-certificates curl git uidmap dbus-user-session systemd-container python3
  install -m 0755 -d /etc/apt/keyrings
  [ -f /etc/apt/keyrings/docker.asc ] || curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
  . /etc/os-release
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian $VERSION_CODENAME stable" \
    > /etc/apt/sources.list.d/docker.list
  apt-get update
  apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin docker-ce-rootless-extras
else
  echo "already installed"
fi
if [ "$DISABLE_ROOT_DOCKER" = 1 ]; then
  systemctl disable --now docker.service docker.socket || true
else
  echo "root Docker daemon left as it is (use --disable-root-docker if nothing else on this VM uses it)"
fi

step "2. The city user, HOME=/srv/city/home, owner of /srv/city"
mkdir -p /srv/city
id city >/dev/null 2>&1 || useradd --create-home --home-dir /srv/city/home --shell /bin/bash city
chown city:city /srv/city && chmod 700 /srv/city   # never chown -R: it would break Docker's volume files
CITY_UID="$(id -u city)"
grep -q '^city:' /etc/subuid || echo "city:100000:65536" >> /etc/subuid
grep -q '^city:' /etc/subgid || echo "city:100000:65536" >> /etc/subgid

step "3. Delegate CPU, memory, IO and process limits to user services"
mkdir -p /etc/systemd/system/user@.service.d
printf '[Service]\nDelegate=cpu cpuset io memory pids\n' > /etc/systemd/system/user@.service.d/delegate.conf
systemctl daemon-reload

step "4. Lingering, so the city's Docker starts at boot"
loginctl enable-linger city
systemctl start "user@$CITY_UID.service"

step "5. Rootless Docker for city"
as_city() {
  runuser -u city -- env HOME=/srv/city/home XDG_RUNTIME_DIR="/run/user/$CITY_UID" \
    DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$CITY_UID/bus" sh -c "$1"
}
as_city 'systemctl --user is-enabled docker >/dev/null 2>&1 || dockerd-rootless-setuptool.sh install'
as_city 'systemctl --user enable --now docker'
PROFILE=/srv/city/home/.profile
grep -q 'DOCKER_HOST=' "$PROFILE" 2>/dev/null || {
  printf '\n# Agentopolis: always the rootless daemon\nexport XDG_RUNTIME_DIR=/run/user/%s\nexport DOCKER_HOST=unix:///run/user/%s/docker.sock\n' \
    "$CITY_UID" "$CITY_UID" >> "$PROFILE"
  chown city:city "$PROFILE"
}

step "6. unattended-upgrades for Debian security and Docker, with needrestart"
apt-get install -y unattended-upgrades needrestart
cat > /etc/apt/apt.conf.d/52agentopolis-unattended <<CONF
Unattended-Upgrade::Origins-Pattern {
        "origin=Debian,codename=\${distro_codename}-security,label=Debian-Security";
        "origin=Docker,label=Docker CE";
};
Unattended-Upgrade::Automatic-Reboot "$AUTO_REBOOT";
Unattended-Upgrade::Automatic-Reboot-Time "04:30";
CONF
printf 'APT::Periodic::Update-Package-Lists "1";\nAPT::Periodic::Unattended-Upgrade "1";\n' > /etc/apt/apt.conf.d/20auto-upgrades
systemctl enable --now unattended-upgrades

step "7. 4 GB swap file"
if [ "$SWAP" = 1 ] && ! swapon --show=NAME --noheadings | grep -q .; then
  if [ "$(blkid -o value -s TYPE /swapfile 2>/dev/null)" != swap ]; then
    rm -f /swapfile   # left by a run that stopped half-way: no swap signature, so not usable
    install -m 600 /dev/null /swapfile
    fallocate -l 4G /swapfile || { rm -f /swapfile; echo "fallocate failed: is the disk full? (df -h /)" >&2; exit 1; }
    mkswap /swapfile
  fi
  chmod 600 /swapfile
  swapon /swapfile
  grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
else
  echo "swap already present (or --no-swap)"
fi

step "8. Status reporter units: boot, shutdown, 6-hourly heartbeat"
for unit in city-status.service city-status-heartbeat.service city-status-heartbeat.timer; do
  sed "s/@UID@/$CITY_UID/g" "$APP/ops/systemd/$unit" > "/etc/systemd/system/$unit"
done
systemctl daemon-reload
systemctl enable city-status.service city-status-heartbeat.timer
systemctl start city-status-heartbeat.timer
# Started now so that the next shutdown is reported too (this pushes one "boot" report now,
# or skips it if ops/status.py init has not been run yet).
systemctl start --no-block city-status.service

printf '\nDone. Next, as city (machinectl shell city@): cd %s && ./ops/make-secrets.sh && docker compose up -d --build\n' "$APP"
printf 'nginx: add ops/nginx/city.location.conf to your server block, then: nginx -t && systemctl reload nginx\n'
