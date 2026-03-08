#!/usr/bin/env bash
# ============================================================
#  wait_and_notify.sh
#
#  Polls FreeSWITCH until softphone <ext> is registered,
#  then immediately fires a voice notification INVITE.
#
#  Usage:  ./scripts/wait_and_notify.sh [ext]   (default: 1000)
# ============================================================
set -euo pipefail

EXT="${1:-1000}"
CONTAINER="${CONTAINER:-freeswitch}"

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'
CYAN='\033[0;36m'; BOLD='\033[1m'; NC='\033[0m'
info()    { echo -e "${CYAN}[INFO ]${NC}  $*"; }
ok()      { echo -e "${GREEN}[ OK  ]${NC}  $*"; }
warn()    { echo -e "${YELLOW}[WARN ]${NC}  $*"; }
section() { echo -e "\n${BOLD}$*${NC}"; }

fs() { docker exec "${CONTAINER}" fs_cli -x "$@" 2>&1; }

# ── Print softphone setup instructions ────────────────────────
section "=================================================="
echo -e "  FreeSWITCH Voice Notification — Live Test"
section "=================================================="
echo ""
info "Configure your SIP softphone with these settings:"
echo ""
echo -e "  ${BOLD}SIP Server / Registrar:${NC}  127.0.0.1"
echo -e "  ${BOLD}Port:${NC}                    5060"
echo -e "  ${BOLD}Transport:${NC}               UDP"
echo -e "  ${BOLD}Username:${NC}                ${EXT}"
echo -e "  ${BOLD}Password:${NC}                1234"
echo -e "  ${BOLD}Domain:${NC}                  127.0.0.1"
echo ""
echo -e "  Recommended softphones (free):"
echo -e "    Linphone:  https://www.linphone.org/en/linphone-desktop"
echo -e "    Zoiper:    https://www.zoiper.com/en/voip-softphone/download/current"
echo -e "    Telephone: brew install --cask telephone"
echo ""

# ── Print SIP profile state ───────────────────────────────────
section "── FreeSWITCH SIP profile ──"
PROFILE_INFO=$(fs "sofia status profile internal" | grep -E "SIP-IP|RTP-IP|Ext-SIP|Ext-RTP|URL\b" | head -6)
echo "${PROFILE_INFO}"
echo ""

# ── Wait for registration ─────────────────────────────────────
section "── Waiting for softphone ${EXT} to register ... ──"
info "(Press Ctrl-C to cancel)"
echo ""

POLL_INTERVAL=2
MAX_WAIT=300          # wait up to 5 minutes
elapsed=0

while true; do
    REG=$(fs "sofia status profile internal reg" 2>&1)
    if echo "${REG}" | grep -q "sip:${EXT}@\|id=\"${EXT}\"\|${EXT}:"; then
        ok "Softphone ${EXT} REGISTERED!"
        echo ""
        echo "${REG}" | grep -E "${EXT}" | head -3
        break
    fi
    elapsed=$((elapsed + POLL_INTERVAL))
    if (( elapsed % 10 == 0 )); then
        info "[${elapsed}s] Still waiting for ${EXT} to register..."
    fi
    if (( elapsed >= MAX_WAIT )); then
        warn "Timeout: softphone did not register within ${MAX_WAIT}s."
        warn "Check softphone settings and try again."
        exit 1
    fi
    sleep "${POLL_INTERVAL}"
done

# ── Slight delay to allow registration to stabilise ──────────
sleep 1

# ── Fire the notification call ─────────────────────────────────
DOMAIN=$(fs "eval \${domain}" | tr -d '\r\n')
section "── Sending SIP INVITE to ${EXT}@${DOMAIN} ──"
echo ""
info "Call-flow:"
info "  FS ──INVITE──►  Softphone ${EXT}  (your phone rings)"
info "  You answer      ◄──200 OK──"
info "  FS ──RTP audio──►  You hear the notification"
info "  FS ──BYE──►  (after playback)"
echo ""

CMD="bgapi originate {originate_timeout=30,originate_caller_id_name=NOTIFICATION,originate_caller_id_number=9999,ignore_early_media=true}sofia/internal/${EXT}@${DOMAIN} 7785 XML default"
info "Originating: sofia/internal/${EXT}@${DOMAIN} → ext 7785"
RESULT=$(fs "${CMD}")

if echo "${RESULT}" | grep -qE "[+]OK|Job-UUID"; then
    ok "INVITE sent!  Job: ${RESULT}"
    echo ""
    echo -e "  ${BOLD}>>> Your softphone should ring NOW <<<${NC}"
    echo -e "  ${BOLD}>>> Answer it to hear the notification audio <<<${NC}"
    echo ""
    info "Monitoring call for up to 35 s..."
    echo ""

    # Show live channel/log updates while call is in progress
    for i in $(seq 1 18); do
        sleep 2
        CH=$(fs "show channels count" | tr -d '\r' | head -1)
        LOG=$(docker exec "${CONTAINER}" tail -5 /var/log/freeswitch/freeswitch.log 2>/dev/null \
              | grep -E "7785|PLAYBACK|ANSWER|HANGUP" | tail -2 || true)
        if [[ -n "${LOG}" ]]; then
            info "  [+$((i*2))s] ${LOG}"
        elif echo "${CH}" | grep -qE "^[1-9]"; then
            info "  [+$((i*2))s] Active channels: ${CH}"
        fi
    done

    # Final check
    fs "hupall" > /dev/null 2>&1 || true

    section "── Call-Flow Evidence ──"
    LOG_TAIL=$(docker exec "${CONTAINER}" tail -80 /var/log/freeswitch/freeswitch.log 2>/dev/null || true)
    pass=0
    for MARKER in \
        "[7785] Voice Notification: call answered" \
        "PLAYBACK_START" \
        "PLAYBACK_STOP" \
        "[7785] Voice Notification: PLAYBACK_STOP"
    do
        if echo "${LOG_TAIL}" | grep -q "${MARKER}"; then
            ok "  ${MARKER}"
            pass=$((pass+1))
        else
            warn "  NOT FOUND: ${MARKER}"
        fi
    done
    echo ""
    if (( pass >= 3 )); then
        ok "CALL-FLOW VERIFIED  (${pass}/4 log markers confirmed)"
        ok "FreeSWITCH sent INVITE, softphone answered, audio played, call hung up."
    else
        warn "Only ${pass}/4 markers found."
        warn "Did you answer the call within the 30s timeout?"
        warn "Try:  ./scripts/test_notification.sh call ${EXT}"
    fi
else
    echo -e "${RED}[ERROR]${NC}  Originate failed: ${RESULT}"
    echo ""
    warn "The call could not be placed.  Troubleshoot:"
    warn "  Registration check: docker exec freeswitch fs_cli -x 'sofia status profile internal reg'"
    warn "  Manual call:        ./scripts/test_notification.sh call ${EXT}"
    exit 1
fi
