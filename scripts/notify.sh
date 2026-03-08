#!/usr/bin/env bash
# =============================================================================
# notify.sh — Send a voice notification to a registered softphone
#
# Usage:
#   ./scripts/notify.sh [EXTENSION]
#   ./scripts/notify.sh          # defaults to extension 1000
#   ./scripts/notify.sh 2000     # call extension 2000
#
# What it does:
#   1. Checks FreeSWITCH is running
#   2. Confirms the target extension is registered
#   3. Fires:  originate user/<ext> → dialplan ext 7785 (voice-notification)
#   4. FreeSWITCH sends INVITE → softphone answers → plays notification.wav → hangs up
# =============================================================================

set -euo pipefail

CONTAINER="${FS_CONTAINER:-freeswitch}"
EXT="${1:-1000}"
DIALPLAN_EXT="7785"

# ── helpers ──────────────────────────────────────────────────────────────────
fs() { docker exec "$CONTAINER" fs_cli -x "$1"; }

log()  { echo "[notify] $*"; }
err()  { echo "[notify] ERROR: $*" >&2; exit 1; }

# ── 1. FreeSWITCH alive? ─────────────────────────────────────────────────────
log "Checking FreeSWITCH status..."
fs "status" | grep -q "is ready" || err "FreeSWITCH is not ready. Run: docker compose up -d"
log "FreeSWITCH is ready."

# ── 2. Extension registered? ─────────────────────────────────────────────────
log "Checking registration for extension $EXT..."
REGS=$(fs "show registrations")
if ! echo "$REGS" | grep -q "^${EXT},"; then
    echo ""
    echo "$REGS"
    echo ""
    err "Extension $EXT is not registered. Open Zoiper and check the account status."
fi
log "Extension $EXT is registered."

# ── 3. Fire the notification call ────────────────────────────────────────────
log "Sending notification INVITE to extension $EXT → dialplan $DIALPLAN_EXT ..."
RESULT=$(fs "bgapi originate user/${EXT} ${DIALPLAN_EXT} XML default")
echo "[notify] FS response: $RESULT"

if echo "$RESULT" | grep -q "+OK"; then
    log "Call dispatched. Answer the call on your softphone."
    log "You should hear: \"Hello. I am OK. This is a test notification from FreeSWITCH.\""
else
    err "originate failed: $RESULT"
fi

# ── 4. Tail the relevant log lines ───────────────────────────────────────────
log "Waiting for call to complete (max ~15s)..."
sleep 12

echo ""
echo "── FreeSWITCH call log ──────────────────────────────────────────────────"
docker logs "$CONTAINER" --since=30s 2>&1 \
    | grep -E "7785|PLAYBACK|notification\.wav|CHANNEL_ANSWER|NORMAL_CLEARING|voice.notification" \
    | grep -v "signalwire\|curl" \
    || echo "(no matching log lines — call may have completed earlier)"
echo "────────────────────────────────────────────────────────────────────────"
echo ""
log "Done."
