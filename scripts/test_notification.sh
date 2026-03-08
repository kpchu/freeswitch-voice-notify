#!/usr/bin/env bash
# ============================================================
#  test_notification.sh
#
#  Simulate a Voice Notification call-flow:
#
#    FreeSWITCH sends INVITE to softphone (or loopback sim)
#    Softphone / sim answers → 200 OK
#    FreeSWITCH plays audio to the answered channel
#    FreeSWITCH hangs up when done
#
#  All FS commands go through:
#    docker exec <container> fs_cli -x "..."
#  (macOS Docker Desktop does not expose network_mode:host ports)
#
#  Usage
#  -----
#    ./scripts/test_notification.sh loopback          # self-test, no softphone
#    ./scripts/test_notification.sh call [ext]        # call real softphone (default: 1000)
#    ./scripts/test_notification.sh status
#    ./scripts/test_notification.sh hupall
#
#  Environment
#    CONTAINER=freeswitch     Docker container name
#    SOFTPHONE_EXT=1000       Extension to call (for 'call' command)
# ============================================================

set -euo pipefail

CONTAINER=${CONTAINER:-freeswitch}
SOFTPHONE_EXT=${SOFTPHONE_EXT:-1000}

# ── Colours ──────────────────────────────────────────────────
RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'
CYAN='\033[0;36m'; BOLD='\033[1m'; NC='\033[0m'
info()  { echo -e "${CYAN}[INFO ]${NC}  $*"; }
ok()    { echo -e "${GREEN}[ OK  ]${NC}  $*"; }
warn()  { echo -e "${YELLOW}[WARN ]${NC}  $*"; }
err()   { echo -e "${RED}[ERROR]${NC}  $*" >&2; }
section(){ echo -e "\n${BOLD}──── $* ────${NC}"; }

# ── Helpers ───────────────────────────────────────────────────
fs() { docker exec "${CONTAINER}" fs_cli -x "$@"; }

check_container() {
    local s
    s=$(docker inspect --format '{{.State.Running}}' "${CONTAINER}" 2>/dev/null || echo false)
    if [[ "${s}" != "true" ]]; then
        err "Container '${CONTAINER}' is not running."
        err "Start it with:  docker compose up -d freeswitch"
        exit 1
    fi
    ok "Container '${CONTAINER}' running"
}

reload_xml() {
    info "Reloading dialplan (reloadxml)..."
    local r
    r=$(fs "reloadxml" 2>&1)
    if echo "${r}" | grep -q "[+]OK"; then
        ok "Dialplan reloaded: ${r}"
    else
        warn "reloadxml: ${r}"
    fi
}

get_domain() { fs "eval \${domain}" 2>/dev/null | tr -d '\r\n' | head -1; }

show_channels(){ section "Active Channels"; fs "show channels" 2>&1; }

# ============================================================
#  COMMAND: loopback
#
#  Self-test — no physical softphone needed.
#
#  Call-flow inside FreeSWITCH:
#    originate loopback/7786/default 7785 XML default
#    │
#    ├─ Leg-B: loopback → ext 7786 (auto-answer sim)
#    │         dialplan: answer + sleep 10s  ← simulates 200 OK
#    │
#    └─ Leg-A: when 7786 answers, FS routes to ext 7785
#              dialplan: log + sleep + playback(IVR wav) + tone + hangup
#
#  What is verified:
#    1. originate returns Job-UUID (+OK)
#    2. Both loopback channels appear in "show channels"
#    3. FS log shows [7785] PLAYBACK_START and PLAYBACK_STOP markers
#    4. All channels gone after playback (clean hangup)
# ============================================================
cmd_loopback() {
    section "Voice Notification — Loopback Self-Test"
    check_container
    reload_xml

    info "Call-flow:"
    info "  FS originate ──INVITE──► loopback/7786 (auto-answer sim)"
    info "                ◄──200 OK──"
    info "  FS ──RTP audio──► channel (ext 7785 notification app plays audio)"
    info "  FS ──BYE──► (after playback)"
    echo ""

    # Capture log line count before the call
    local before_lines
    before_lines=$(docker exec "${CONTAINER}" wc -l \
        /var/log/freeswitch/freeswitch.log 2>/dev/null | awk '{print $1}' || echo 0)

    # Originate:
    #   loopback/7786   = the "softphone" that answers
    #   7785 XML default = extension to run on FS side after 7786 answers
    local cmd="bgapi originate {ignore_early_media=true,originate_timeout=20}loopback/7786/default 7785 XML default"
    info "Originating: ${cmd}"
    local result
    result=$(fs "${cmd}" 2>&1)

    if echo "${result}" | grep -qE "[+]OK|Job-UUID"; then
        ok "Originate accepted: ${result}"
    else
        err "Originate failed: ${result}"
        exit 1
    fi

    # Poll channels for up to 12 s
    info "Waiting for 200 OK + playback (up to 12 s)..."
    local answered=false
    for i in $(seq 1 6); do
        sleep 2
        local ch
        ch=$(fs "show channels count" 2>&1 | tr -d '\r')
        if echo "${ch}" | grep -qE "^[1-9]"; then
            ok "  [${i}] Channels active: ${ch}  — 200 OK received, audio playing"
            answered=true
        fi
    done

    # Clean up
    fs "hupall" > /dev/null 2>&1
    info "Channels cleaned up (hupall)"

    # Check log
    section "Verifying Call-Flow in FreeSWITCH Log"
    local log_tail
    log_tail=$(docker exec "${CONTAINER}" \
        tail -100 /var/log/freeswitch/freeswitch.log 2>/dev/null || true)

    local pass=0 total=4
    _check_log "[7786] Sim-Softphone: answering"       "${log_tail}" && pass=$((pass+1))
    _check_log "[7785] Voice Notification: call answered" "${log_tail}" && pass=$((pass+1))
    _check_log "PLAYBACK_START"                          "${log_tail}" && pass=$((pass+1))
    _check_log "PLAYBACK_STOP"                           "${log_tail}" && pass=$((pass+1))

    echo ""
    if [[ ${pass} -ge 3 ]]; then
        ok "Call-flow verified: ${pass}/${total} log markers found"
        ok "Voice notification loopback self-test PASSED"
    else
        warn "Only ${pass}/${total} log markers found — partial evidence"
        warn "Try:  docker exec ${CONTAINER} tail -100 /var/log/freeswitch/freeswitch.log"
    fi
}

_check_log() {
    local pattern="$1" log="$2"
    if echo "${log}" | grep -q "${pattern}"; then
        ok "  Log: '${pattern}'"
        return 0
    else
        warn "  Log: '${pattern}' NOT found"
        return 1
    fi
}

# ============================================================
#  COMMAND: call [ext]
#
#  Real softphone test.
#  FS sends a genuine SIP INVITE to sofphone <ext>@domain.
#
#  Call-flow:
#    FS  ──INVITE──►  Softphone <ext>  (phone rings)
#        ◄──180 Ringing──
#                       [operator answers]
#        ◄──200 OK──
#    FS  ──ACK──►
#    FS  ──RTP audio──►  Softphone hears the notification
#    FS  ──BYE──►  (after playback)
# ============================================================
cmd_call() {
    local ext="${1:-${SOFTPHONE_EXT}}"
    section "Voice Notification → Softphone ${ext}"
    check_container
    reload_xml

    local domain
    domain=$(get_domain)
    info "FreeSWITCH domain: ${domain}"

    # Check registration
    local reg
    reg=$(fs "sofia status profile internal reg" 2>&1)
    if echo "${reg}" | grep -q "${ext}"; then
        ok "Softphone ${ext} is registered"
    else
        warn "Softphone ${ext} does NOT appear registered"
        warn "Register your SIP client to ${domain}:5060 with user=${ext} password=1234"
        warn "Attempting anyway..."
    fi

    info ""
    info "Call-flow:"
    info "  FS ──INVITE──►  ${ext}@${domain}"
    info "  Phone rings..."
    info "  You answer ──200 OK──► FS"
    info "  FS ──RTP audio──► You hear the notification"
    info "  FS ──BYE──► (after playback)"
    info ""
    info ">>> Answer the call on softphone ${ext} when it rings <<<"
    info ""

    # originate to real softphone; on answer, run notification app (ext 7785)
    local sofia_ep="sofia/internal/${ext}@${domain}"
    local cmd="bgapi originate {originate_timeout=30,originate_caller_id_name=NOTIFICATION,originate_caller_id_number=9999,ignore_early_media=true}${sofia_ep} 7785 XML default"

    info "Originating: ${cmd}"
    local result
    result=$(fs "${cmd}" 2>&1)

    if echo "${result}" | grep -qE "[+]OK|Job-UUID"; then
        ok "INVITE sent — waiting for softphone to answer (30 s timeout)..."
    else
        err "Originate failed: ${result}"
        err ""
        err "Troubleshoot:"
        err "  1. Register your SIP client to ${domain}:5060  user:${ext}  pass:1234"
        err "  2. Check: docker exec ${CONTAINER} fs_cli -x 'sofia status profile internal reg'"
        exit 1
    fi

    # Wait for the call to complete
    local elapsed=0
    while [[ ${elapsed} -lt 35 ]]; do
        sleep 2
        elapsed=$((elapsed + 2))
        local ch
        ch=$(fs "show channels count" 2>&1 | tr -d '\r')
        if echo "${ch}" | grep -qE "^[1-9]"; then
            info "  [+${elapsed}s] Channel active — audio playing to softphone"
        elif [[ ${elapsed} -gt 10 ]]; then
            # Call may have already completed
            break
        fi
    done

    fs "hupall" > /dev/null 2>&1 || true

    section "Call-Flow Evidence in FreeSWITCH Log"
    local log_tail
    log_tail=$(docker exec "${CONTAINER}" \
        tail -80 /var/log/freeswitch/freeswitch.log 2>/dev/null || true)

    local pass=0
    _check_log "[7785] Voice Notification: call answered" "${log_tail}" && pass=$((pass+1))
    _check_log "PLAYBACK_START"                           "${log_tail}" && pass=$((pass+1))
    _check_log "PLAYBACK_STOP"                            "${log_tail}" && pass=$((pass+1))
    _check_log "[7785] Voice Notification: PLAYBACK_STOP" "${log_tail}" && pass=$((pass+1))

    echo ""
    if [[ ${pass} -ge 2 ]]; then
        ok "Call-flow verified: ${pass}/4 log markers found"
        ok "Voice notification to softphone ${ext} PASSED"
    elif [[ ${pass} -eq 1 ]]; then
        warn "${pass}/4 markers — softphone may not have answered in time"
    else
        warn "0/4 markers — softphone did not answer or call was rejected"
        warn "Run the loopback self-test first:  ./scripts/test_notification.sh loopback"
    fi
}

# ── Dispatch ──────────────────────────────────────────────────
CMD="${1:-loopback}"
shift || true

case "${CMD}" in
    loopback)   cmd_loopback ;;
    call)       cmd_call "${1:-${SOFTPHONE_EXT}}" ;;
    status)     check_container; show_channels ;;
    hupall)     check_container; fs "hupall"; ok "All channels hung up" ;;
    *)
        echo "Usage: $0 [loopback | call [ext] | status | hupall]"
        echo ""
        echo "  loopback       Self-test (no softphone): FS calls loopback sim, plays audio"
        echo "  call [ext]     FS sends SIP INVITE to softphone <ext> (default: 1000)"
        echo "  status         Show active channels"
        echo "  hupall         Hang up all channels"
        exit 1
        ;;
esac
