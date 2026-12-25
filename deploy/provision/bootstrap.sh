#!/usr/bin/env bash
# Prepare a fresh Ubuntu 24.04 LTS VM for Kioku (architecture Part I §10, Part II §7).
# Provider-agnostic: any VM with a static public IP and an attached block volume.
# Idempotent: safe to re-run after changing a variable.
#
#   sudo DEPLOY_SSH_PUBKEY="ssh-ed25519 AAAA... you@laptop" \
#        ADMIN_CIDR=203.0.113.7/32 \
#        DATA_DEVICE=/dev/disk/by-id/<volume-id> \
#        bash bootstrap.sh
#
# Variables (all optional except where noted):
#   DEPLOY_USER        login + deploy user (default kioku); in groups sudo and docker
#   DEPLOY_SSH_PUBKEY  public key(s) to add to DEPLOY_USER (required unless it already has keys)
#   ADMIN_CIDR         source allowed to reach SSH (default 0.0.0.0/0: set it!)
#   SSH_PORT           default 22
#   DATA_DEVICE        block device for /data. Formatted ext4 ONLY if it has no filesystem.
#                      Unset: /data is a plain directory on the OS disk (not recommended)
#   DATA_MOUNT         default /data
#   SWAP_SIZE          swap file size (default 2G; 0 disables)
#   AUTO_REBOOT_TIME   unattended-upgrades reboot time when required (default 04:30; "" = never)
#   KIOKU_DIR          checkout location (default /opt/kioku)
#
# What it does: packages, deploy user, SSH key-only (no passwords, no root), ufw, fail2ban
# (sshd + Caddy auth jails), unattended-upgrades, Docker CE + compose plugin, /data mount,
# swap, sysctl, chrony (UTC).
set -euo pipefail

DEPLOY_USER=${DEPLOY_USER:-kioku}
DEPLOY_SSH_PUBKEY=${DEPLOY_SSH_PUBKEY:-}
ADMIN_CIDR=${ADMIN_CIDR:-0.0.0.0/0}
SSH_PORT=${SSH_PORT:-22}
DATA_DEVICE=${DATA_DEVICE:-}
DATA_MOUNT=${DATA_MOUNT:-/data}
SWAP_SIZE=${SWAP_SIZE:-2G}
AUTO_REBOOT_TIME=${AUTO_REBOOT_TIME-04:30}
KIOKU_DIR=${KIOKU_DIR:-/opt/kioku}

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
FAIL2BAN_SRC=$SCRIPT_DIR/../fail2ban

log() { printf '\n==> %s\n' "$*"; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

[[ $EUID -eq 0 ]] || die "run as root (sudo)"
# shellcheck source=/dev/null
. /etc/os-release
[[ "${ID:-}" == "ubuntu" ]] || die "Ubuntu expected (found ${ID:-unknown})"
[[ "${VERSION_ID:-}" == "24.04" ]] || echo "warning: tested on Ubuntu 24.04, found ${VERSION_ID:-?}" >&2
[[ -d "$FAIL2BAN_SRC" ]] || die "run from a checkout: $FAIL2BAN_SRC not found"

export DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a
# Keep locally modified config files (e.g. sshd) on package upgrades, never prompt.
APT_OPTS=(-y -q -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold)

# --- Packages -----------------------------------------------------------------------------
log "packages"
apt-get update -q
apt-get "${APT_OPTS[@]}" upgrade
apt-get install "${APT_OPTS[@]}" --no-install-recommends \
  ca-certificates curl gnupg git jq ufw fail2ban python3-systemd unattended-upgrades \
  apt-listchanges chrony needrestart

# --- Time ---------------------------------------------------------------------------------
log "time: UTC + chrony"
timedatectl set-timezone UTC
systemctl enable --now chrony

# --- Deploy user --------------------------------------------------------------------------
log "user ${DEPLOY_USER}"
if ! id "$DEPLOY_USER" > /dev/null 2>&1; then
  useradd --create-home --shell /bin/bash "$DEPLOY_USER"
fi
usermod -aG sudo "$DEPLOY_USER"
# Key-only account: no password, sudo without one (the SSH key is the credential).
passwd -l "$DEPLOY_USER" > /dev/null
install -m 0440 /dev/stdin "/etc/sudoers.d/90-${DEPLOY_USER}" <<< "${DEPLOY_USER} ALL=(ALL) NOPASSWD:ALL"
visudo -cq

home=$(getent passwd "$DEPLOY_USER" | cut -d: -f6)
install -d -m 0700 -o "$DEPLOY_USER" -g "$DEPLOY_USER" "$home/.ssh"
auth_keys=$home/.ssh/authorized_keys
touch "$auth_keys"
if [[ -n "$DEPLOY_SSH_PUBKEY" ]]; then
  while IFS= read -r key; do
    [[ -z "$key" ]] && continue
    grep -qxF "$key" "$auth_keys" || echo "$key" >> "$auth_keys"
  done <<< "$DEPLOY_SSH_PUBKEY"
fi
chown "$DEPLOY_USER:$DEPLOY_USER" "$auth_keys"
chmod 0600 "$auth_keys"
grep -qE '^(ssh-|ecdsa-|sk-)' "$auth_keys" \
  || die "no SSH key for ${DEPLOY_USER}: set DEPLOY_SSH_PUBKEY (refusing to lock you out)"

# --- SSH: key-only, no root ----------------------------------------------------------------
log "sshd hardening"
# 10- sorts before the provider's 50-cloud-init.conf; sshd keeps the first value it reads.
cat > /etc/ssh/sshd_config.d/10-kioku.conf <<EOF
Port ${SSH_PORT}
PermitRootLogin no
PasswordAuthentication no
KbdInteractiveAuthentication no
PubkeyAuthentication yes
AuthenticationMethods publickey
PermitEmptyPasswords no
X11Forwarding no
AllowAgentForwarding no
# AllowTcpForwarding stays on: Grafana/Prometheus are reached through an SSH tunnel.
MaxAuthTries 3
LoginGraceTime 30
ClientAliveInterval 300
AllowUsers ${DEPLOY_USER}
EOF
sshd -t
systemctl reload ssh 2> /dev/null || systemctl restart ssh
# Ubuntu 24.04 uses socket activation: the port comes from ssh.socket.
if [[ "$SSH_PORT" != "22" ]] && systemctl is-enabled ssh.socket > /dev/null 2>&1; then
  install -d /etc/systemd/system/ssh.socket.d
  printf '[Socket]\nListenStream=\nListenStream=%s\n' "$SSH_PORT" > /etc/systemd/system/ssh.socket.d/10-kioku.conf
  systemctl daemon-reload
  systemctl restart ssh.socket
fi

# --- Firewall -----------------------------------------------------------------------------
log "ufw: 80, 443 from anywhere; SSH from ${ADMIN_CIDR}"
[[ "$ADMIN_CIDR" == "0.0.0.0/0" ]] && echo "warning: ADMIN_CIDR not set, SSH open to the world (key-only + fail2ban)" >&2
ufw default deny incoming > /dev/null
ufw default allow outgoing > /dev/null
ufw allow 80/tcp comment 'ACME + redirect' > /dev/null
ufw allow 443/tcp comment 'HTTPS' > /dev/null
ufw allow 443/udp comment 'HTTP/3' > /dev/null
ufw allow from "$ADMIN_CIDR" to any port "$SSH_PORT" proto tcp comment 'SSH admin' > /dev/null
ufw --force enable > /dev/null
ufw status verbose
# NOTE: Docker publishes ports through its own iptables chains, before ufw. Only Caddy
# publishes public ports (80/443); Grafana/Prometheus bind to 127.0.0.1. Keep the provider
# firewall (security group) in front with the same rules.

# --- Kernel / sysctl ----------------------------------------------------------------------
log "sysctl"
cat > /etc/sysctl.d/90-kioku.conf <<'EOF'
# Network hardening
net.ipv4.tcp_syncookies = 1
net.ipv4.conf.all.rp_filter = 1
net.ipv4.conf.default.rp_filter = 1
net.ipv4.conf.all.accept_redirects = 0
net.ipv4.conf.default.accept_redirects = 0
net.ipv6.conf.all.accept_redirects = 0
net.ipv6.conf.default.accept_redirects = 0
net.ipv4.conf.all.send_redirects = 0
net.ipv4.conf.default.send_redirects = 0
net.ipv4.conf.all.accept_source_route = 0
net.ipv6.conf.all.accept_source_route = 0
net.ipv4.conf.all.log_martians = 1
net.ipv4.icmp_echo_ignore_broadcasts = 1
# Kernel
kernel.kptr_restrict = 2
kernel.dmesg_restrict = 1
fs.protected_hardlinks = 1
fs.protected_symlinks = 1
# Many concurrent SSE / range connections
net.core.somaxconn = 4096
fs.file-max = 1048576
# Swap only under pressure
vm.swappiness = 10
EOF
sysctl --system > /dev/null

# --- Swap ---------------------------------------------------------------------------------
if [[ "$SWAP_SIZE" != "0" ]]; then
  log "swap ${SWAP_SIZE}"
  if ! grep -qx /swapfile <<< "$(swapon --show=NAME --noheadings)"; then
    [[ -f /swapfile ]] || fallocate -l "$SWAP_SIZE" /swapfile
    chmod 600 /swapfile
    mkswap /swapfile > /dev/null
    swapon /swapfile
  fi
  grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

# --- Data volume --------------------------------------------------------------------------
log "data volume at ${DATA_MOUNT}"
mkdir -p "$DATA_MOUNT"
if [[ -n "$DATA_DEVICE" ]]; then
  [[ -b "$DATA_DEVICE" ]] || die "DATA_DEVICE $DATA_DEVICE is not a block device"
  if ! blkid "$DATA_DEVICE" > /dev/null 2>&1; then
    echo "no filesystem on $DATA_DEVICE: creating ext4"
    mkfs.ext4 -q -L kioku-data "$DATA_DEVICE"
  fi
  uuid=$(blkid -s UUID -o value "$DATA_DEVICE")
  [[ -n "$uuid" ]] || die "could not read the UUID of $DATA_DEVICE"
  if ! grep -q "UUID=${uuid}" /etc/fstab; then
    # nofail: the VM still boots (for repair) if the volume is detached.
    echo "UUID=${uuid} ${DATA_MOUNT} ext4 defaults,noatime,nofail 0 2" >> /etc/fstab
  fi
  systemctl daemon-reload
  mountpoint -q "$DATA_MOUNT" || mount "$DATA_MOUNT"
else
  echo "warning: DATA_DEVICE not set, ${DATA_MOUNT} is on the OS disk" >&2
fi
install -d -m 0755 "$DATA_MOUNT"/{postgres,minio,caddy,caddy/data,caddy/config,caddy/logs}

# --- Docker CE ----------------------------------------------------------------------------
log "docker"
if [[ ! -f /etc/apt/keyrings/docker.asc ]]; then
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
fi
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu ${VERSION_CODENAME} stable" \
  > /etc/apt/sources.list.d/docker.list
apt-get update -q
apt-get install "${APT_OPTS[@]}" docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
install -d /etc/docker
cat > /etc/docker/daemon.json <<'EOF'
{
  "log-driver": "json-file",
  "log-opts": { "max-size": "10m", "max-file": "5" },
  "live-restore": true,
  "no-new-privileges": true
}
EOF
systemctl enable docker > /dev/null
systemctl restart docker
usermod -aG docker "$DEPLOY_USER"
install -d -m 0755 -o "$DEPLOY_USER" -g "$DEPLOY_USER" "$KIOKU_DIR"

# --- fail2ban -----------------------------------------------------------------------------
log "fail2ban"
install -m 0644 "$FAIL2BAN_SRC/filter.d/kioku-caddy-auth.conf" /etc/fail2ban/filter.d/kioku-caddy-auth.conf
ignore_cidr=$ADMIN_CIDR
[[ "$ADMIN_CIDR" == "0.0.0.0/0" ]] && ignore_cidr="" # never whitelist the whole Internet
sed -e "s#@DATA_MOUNT@#${DATA_MOUNT}#g" -e "s#@SSH_PORT@#${SSH_PORT}#g" -e "s#@IGNORE_CIDR@#${ignore_cidr}#g" \
  "$FAIL2BAN_SRC/jail.d/kioku.local" > /etc/fail2ban/jail.d/kioku.local
chmod 0644 /etc/fail2ban/jail.d/kioku.local
# The Caddy jail bans in Docker's DOCKER-USER chain: start after Docker has created it.
install -d /etc/systemd/system/fail2ban.service.d
printf '[Unit]\nAfter=docker.service\nWants=docker.service\n' > /etc/systemd/system/fail2ban.service.d/10-after-docker.conf
touch "$DATA_MOUNT/caddy/logs/api.access.log"
systemctl daemon-reload
systemctl enable fail2ban > /dev/null
systemctl restart fail2ban
fail2ban-client ping > /dev/null

# --- Unattended upgrades ------------------------------------------------------------------
log "unattended-upgrades"
cat > /etc/apt/apt.conf.d/20auto-upgrades <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
APT::Periodic::AutocleanInterval "7";
EOF
{
  echo '// Managed by deploy/provision/bootstrap.sh'
  echo 'Unattended-Upgrade::Remove-Unused-Dependencies "true";'
  if [[ -n "$AUTO_REBOOT_TIME" ]]; then
    echo 'Unattended-Upgrade::Automatic-Reboot "true";'
    echo "Unattended-Upgrade::Automatic-Reboot-Time \"${AUTO_REBOOT_TIME}\";"
  else
    echo 'Unattended-Upgrade::Automatic-Reboot "false";'
  fi
} > /etc/apt/apt.conf.d/52kioku-unattended-upgrades
systemctl enable --now unattended-upgrades > /dev/null

log "done"
cat <<EOF
Next (as ${DEPLOY_USER}, see deploy/README.md "First deploy"):
  git clone <repo> ${KIOKU_DIR} && cd ${KIOKU_DIR}/deploy
  cp .env.example .env && \$EDITOR .env
  scripts/gen-secrets.sh
  docker compose up -d --build
Open a NEW SSH session as ${DEPLOY_USER} before closing this one.
EOF
