#!/usr/bin/env bash
#
# tune-network.sh
# Apply BBR + fq + TCP buffer/timeout tuning on a Marzban/Xray server.
#
# Usage:
#   curl -fsSL https://raw.githubusercontent.com/mashkouk/Marzban/master/scripts/tune-network.sh | sudo bash
#   sudo bash tune-network.sh --dry-run
#
# The script is idempotent: running it again only re-applies the same values.
# It does not restart Marzban, Xray, Docker or any other service.
#
set -euo pipefail

DRY_RUN=0
if [[ "${1:-}" == "--dry-run" ]]; then
    DRY_RUN=1
fi

log()  { printf '\033[1;34m[*]\033[0m %s\n' "$*"; }
ok()   { printf '\033[1;32m[+]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[!]\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31m[x]\033[0m %s\n' "$*" >&2; exit 1; }

run() {
    if [[ $DRY_RUN -eq 1 ]]; then
        printf '    would run: %s\n' "$*"
    else
        "$@"
    fi
}

[[ $EUID -eq 0 ]] || die "Run as root (sudo)."

command -v ip >/dev/null 2>&1 || die "iproute2 is required."
command -v sysctl >/dev/null 2>&1 || die "procps/sysctl is required."

IFACE="${IFACE:-$(ip -4 route show default 2>/dev/null | awk '/^default/ {print $5; exit}')}"
[[ -n "${IFACE:-}" ]] || die "Could not detect the default network interface. Set IFACE=eth0 manually."
[[ -e "/sys/class/net/$IFACE" ]] || die "Interface $IFACE does not exist."

SYSCTL_FILE="/etc/sysctl.d/99-network-tuning.conf"
MODULES_FILE="/etc/modules-load.d/99-network-tuning.conf"
STAMP="$(date +%Y%m%d-%H%M%S)"
BACKUP_DIR="/root/backups"

log "Interface: $IFACE"
log "Kernel:    $(uname -r)"
log "Dry run:   $DRY_RUN"

# --- 1. Kernel modules -------------------------------------------------------
if [[ $DRY_RUN -eq 0 ]]; then
    mkdir -p "$BACKUP_DIR"
    if [[ -f "$SYSCTL_FILE" ]]; then
        cp -a "$SYSCTL_FILE" "$BACKUP_DIR/99-network-tuning.conf.bak-$STAMP"
        ok "Backed up $SYSCTL_FILE -> $BACKUP_DIR/99-network-tuning.conf.bak-$STAMP"
    fi
    modprobe tcp_bbr 2>/dev/null || warn "tcp_bbr module not available in this kernel"
    modprobe sch_fq  2>/dev/null || warn "sch_fq module not available in this kernel"
    mkdir -p /etc/modules-load.d
    printf 'tcp_bbr\nsch_fq\n' > "$MODULES_FILE"
    ok "Persistent modules: $MODULES_FILE"
else
    log "Would load tcp_bbr and sch_fq and write $MODULES_FILE"
fi

# --- 2. sysctl tuning --------------------------------------------------------
read -r -d '' SYSCTL_CONTENT <<'EOF' || true
# Network performance tuning (BBR + fq + TCP buffers/timeouts)
# Managed by tune-network.sh
net.core.default_qdisc = fq
net.ipv4.tcp_congestion_control = bbr

# Keep the congestion window for long-lived idle tunnels
net.ipv4.tcp_slow_start_after_idle = 0

# Queues
net.core.netdev_max_backlog = 16384
net.ipv4.tcp_max_syn_backlog = 4096

# Buffers (16MB max)
net.core.rmem_max = 16777216
net.core.wmem_max = 16777216
net.ipv4.tcp_rmem = 4096 131072 16777216
net.ipv4.tcp_wmem = 4096 16384 16777216

# Faster cleanup of dead/idle sockets
net.ipv4.tcp_keepalive_time = 600
net.ipv4.tcp_keepalive_intvl = 30
net.ipv4.tcp_keepalive_probes = 5
net.ipv4.tcp_fin_timeout = 30
net.ipv4.tcp_tw_reuse = 1
net.ipv4.tcp_notsent_lowat = 131072
EOF

if [[ $DRY_RUN -eq 1 ]]; then
    log "Would write $SYSCTL_FILE with:"
    printf '%s\n' "$SYSCTL_CONTENT" | sed 's/^/    /'
    log "Would run: sysctl -p $SYSCTL_FILE"
else
    printf '%s\n' "$SYSCTL_CONTENT" > "$SYSCTL_FILE"
    chmod 644 "$SYSCTL_FILE"
    ok "Wrote $SYSCTL_FILE"

    # Apply one key at a time so a single unsupported key cannot abort the rest.
    while IFS= read -r line; do
        [[ "$line" =~ ^net\. ]] || continue
        key="${line%%=*}"
        val="${line#*=}"
        key="${key//[[:space:]]/}"
        val="${val#"${val%%[![:space:]]*}"}"
        val="${val%"${val##*[![:space:]]}"}"
        if sysctl -q -w "${key}=${val}" >/dev/null 2>&1; then
            :
        else
            warn "Could not apply: ${key}=${val}"
        fi
    done < "$SYSCTL_FILE"
    ok "Applied sysctl values"
fi

# --- 3. qdisc: fq on the default interface -----------------------------------
if [[ $DRY_RUN -eq 0 ]]; then
    if ! command -v tc >/dev/null 2>&1; then
        warn "tc not found; skipping qdisc setup"
    else
        root_qdisc="$(tc qdisc show dev "$IFACE" 2>/dev/null | head -n1 || true)"
        if grep -q 'qdisc fq ' <<<"$root_qdisc"; then
            ok "qdisc on $IFACE is already fq"
        else
            # mq with fq children is fine; only replace when children are not fq.
            if grep -q 'qdisc mq ' <<<"$root_qdisc" && ! tc qdisc show dev "$IFACE" | grep -q 'fq_codel'; then
                ok "qdisc on $IFACE uses mq with fq children"
            else
                if tc qdisc replace dev "$IFACE" root fq 2>/dev/null; then
                    ok "Set qdisc fq on $IFACE"
                else
                    warn "Could not set qdisc fq on $IFACE (left unchanged)"
                fi
            fi
        fi
    fi
else
    log "Would set qdisc fq on $IFACE (if needed)"
fi

# --- 4. Verify ---------------------------------------------------------------
if [[ $DRY_RUN -eq 0 ]]; then
    echo
    log "Current values:"
    sysctl -n net.ipv4.tcp_congestion_control 2>/dev/null | sed 's/^/    tcp_congestion_control = /' || true
    sysctl -n net.core.default_qdisc           2>/dev/null | sed 's/^/    default_qdisc          = /' || true
    sysctl -n net.ipv4.tcp_slow_start_after_idle 2>/dev/null | sed 's/^/    slow_start_after_idle  = /' || true
    sysctl -n net.core.netdev_max_backlog      2>/dev/null | sed 's/^/    netdev_max_backlog     = /' || true
    sysctl -n net.ipv4.tcp_max_syn_backlog     2>/dev/null | sed 's/^/    max_syn_backlog        = /' || true
    sysctl -n net.core.rmem_max                2>/dev/null | sed 's/^/    rmem_max               = /' || true
    sysctl -n net.core.wmem_max                2>/dev/null | sed 's/^/    wmem_max               = /' || true
    sysctl -n net.ipv4.tcp_rmem                2>/dev/null | sed 's/^/    tcp_rmem               = /' || true
    sysctl -n net.ipv4.tcp_wmem                2>/dev/null | sed 's/^/    tcp_wmem               = /' || true
    sysctl -n net.ipv4.tcp_notsent_lowat       2>/dev/null | sed 's/^/    tcp_notsent_lowat      = /' || true
    command -v tc >/dev/null 2>&1 && tc qdisc show dev "$IFACE" | head -n1 | sed 's/^/    qdisc: /' || true
    echo
    ok "Done. No service was restarted."
    warn "A reboot is not required, but values also persist after reboot."
fi
