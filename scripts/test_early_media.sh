#!/usr/bin/env bash
# ============================================================
#  test_early_media.sh
#
#  Send a SIP INVITE from FreeSWITCH to a softphone,
#  establish early-media (183 Session Progress + SDP), and
#  play audio so the softphone can hear it.
#
#  All FreeSWITCH commands are run via:
#    docker exec freeswitch fs_cli -x "..."
#  because Docker Desktop on macOS does NOT expose
#  network_mode:host ports (8021 ESL) to the macOS host.
#
#  Usage:
#    ./scripts/test_early_media.sh [COMMAND] [OPTIONS]
#
#  Commands:
#    loopback        Self-test: calls ext 7780 via loopback (no softphone needed)
#    probe           Shorter probe call to ext 7782 (used by verify script)
#    call <user_ext> FS sends INVITE to <user_ext>@domain; plays audio on answer
#    early <user_ext> FS sends INVITE to <user_ext> with early-media audio before answer
#    status          Show active channels
#    hupall          Hang up all active test calls
#
#  Examples:
#    ./scripts/test_early_media.sh loopback
#    ./scripts/test_early_media.sh call 1000
#    ./scripts/test_early_media.sh early 1000
# ============================================================

set -euo pipefail

CONTAINER=${CONTAINER:-freeswitch}
TIMEOUT=${TIMEOUT:-30}

# ── Colour helpers ───────────────────────────────────────────
RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'
CYAN='\033[0;36m'; BOLD='\033[1m'; NC='\033[0m'

info()    { echo -e "${CYAN}[INFO]${NC}  $*"; }
ok()      { echo -e "${GREEN}[ OK ]${NC}  $*"; }
warn()    { echo -e "${YELLOW}[WARN]${NC}  $*"; }
error()   { echo -e "${RED}[ERR ]${NC}  $*" >&2; }
section() { echo -e "\n${BOLD}──── $* ────${NC}"; }

# ── Run an fs_cli command inside the container ────────────────
fs() {
    docker exec "${CONTAINER}" fs_cli -x "$@"
}

# ── Ensure the container is running ──────────────────────────
check_container() {
    local state
    state=$(docker inspect --format '{{.State.Running}}' "${CONTAINER}" 2>/dev/null || true)
    if [[ "${state}" != "true" ]]; then
        error "Container '${CONTAINER}' is not running."
        error "Start it with:  docker compose up -d freeswitch"
        exit 1
    fi
    ok "Container '${CONTAINER}' is running"
}

# ── Reload XML dialplan so new extension is picked up ────────
reload_xml() {
    info "Reloading dialplan XML..."
    local result
    result=$(fs "reloadxml")
    if echo "${result}" | grep -iq "OK\|+OK"; then
        ok "Dialplan reloaded: ${result}"
    else
        warn "reloadxml: ${result}"
    fi
}

# ── Get the domain FreeSWITCH is using ───────────────────────
get_domain() {
    fs "eval \${domain}" 2>/dev/null | tr -d '\r\n'
}

# ── Show active channels ──────────────────────────────────────
show_channels() {
    section "Active Channels"
    fs "show channels"
}

# ── Hang up all channels (cleanup) ────────────────────────────
hupall_channels() {
    section "Hanging up all channels"
    fs "hupall"
    ok "All channels hung up"
}

# ─────────────────────────────────────────────────────────────
#  COMMAND: loopback
#  Self-test: originates a call into FreeSWITCH via the
#  loopback endpoint to extension 7780 (early-media dialplan).
#  No real softphone is required.
# ─────────────────────────────────────────────────────────────
cmd_loopback() {
    section "Loopback Early-Media Test → ext 7780"
    check_container
    reload_xml

    info "Originating loopback call to extension 7780 (early-media test)..."
    info "SIP flow: FS creates loopback → hits 7780 → pre_answer (183) → playback → answer (200)"

    local cmd="bgapi originate {ignore_early_media=false,originate_timeout=${TIMEOUT}}loopback/7780/default &park()"
    local result
    result=$(fs "${cmd}")

    if echo "${result}" | grep -qE "Job-UUID|\+OK"; then
        ok "Call originated: ${result}"
        info "Waiting 8 s for early-media audio + answer + playback to complete..."
        sleep 8
        show_channels
        info "Hanging up test call..."
        fs "hupall" > /dev/null
        ok "Loopback early-media test complete."
        echo ""
        info "To see the log output, run:  docker exec ${CONTAINER} tail -50 /var/log/freeswitch/freeswitch.log | grep -E '7780|early|pre_answer|PLAYBACK'"
    else
        error "Originate failed: ${result}"
        exit 1
    fi
}

# ─────────────────────────────────────────────────────────────
#  COMMAND: probe
#  Shorter loopback to ext 7782, used by the verify script.
# ─────────────────────────────────────────────────────────────
cmd_probe() {
    section "Early-Media Probe → ext 7782"
    check_container
    reload_xml

    local cmd="bgapi originate {ignore_early_media=false,originate_timeout=20}loopback/7782/default &park()"
    local result
    result=$(fs "${cmd}")

    if echo "${result}" | grep -qE "Job-UUID|\+OK"; then
        ok "Probe call originated: ${result}"
        sleep 6
        fs "hupall" > /dev/null
        ok "Probe complete."
    else
        error "Probe originate failed: ${result}"
        exit 1
    fi
}

# ─────────────────────────────────────────────────────────────
#  COMMAND: call <user_ext>
#  FS sends a SIP INVITE to <user_ext>@domain.
#  When the softphone answers (200 OK), FS plays audio to it.
#  The softphone user hears: FreeSWITCH tone playback.
# ─────────────────────────────────────────────────────────────
cmd_call() {
    local user_ext="${1:-1000}"
    section "FS → Softphone ${user_ext}: INVITE + Playback on Answer"
    check_container
    reload_xml

    local domain
    domain=$(get_domain)
    info "Domain: ${domain}"
    info "Sending INVITE to sofia/internal/${user_ext}@${domain} ..."
    info "SIP flow: FS sends INVITE → softphone rings → softphone answers → FS plays audio"

    # Check if user is registered
    local reg_check
    reg_check=$(fs "sofia status profile internal reg" 2>/dev/null || true)
    if echo "${reg_check}" | grep -q "${user_ext}"; then
        ok "User ${user_ext} is registered"
    else
        warn "User ${user_ext} does not appear registered – the INVITE will still be sent but may fail"
    fi

    local audio_file="/usr/share/freeswitch/sounds/en/us/callie/ivr/ivr-stay_on_the_line.wav"
    local cmd="bgapi originate {originate_timeout=${TIMEOUT},originate_caller_id_name=FS_EARLY_MEDIA_TEST,originate_caller_id_number=7780,ignore_early_media=false}sofia/internal/${user_ext}@${domain} &playback(${audio_file})"

    info "Command: ${cmd}"
    local result
    result=$(fs "${cmd}")

    if echo "${result}" | grep -qE "Job-UUID|\+OK"; then
        ok "INVITE sent (Job started): ${result}"
        echo ""
        info ">>> Answer the call on your softphone (${user_ext}) now <<<"
        info "    You should hear an IVR audio playback after answering."
        echo ""
        info "Waiting ${TIMEOUT} s for softphone to answer..."
        sleep "${TIMEOUT}" &
        local wait_pid=$!

        local elapsed=0
        while kill -0 ${wait_pid} 2>/dev/null; do
            local ch
            ch=$(fs "show channels count" 2>/dev/null || true)
            if echo "${ch}" | grep -q "^[1-9]"; then
                ok "Active channel detected: ${ch}"
                sleep 2
            fi
            sleep 2
            elapsed=$((elapsed + 2))
        done

        info "Test window ended. Hanging up remaining channels..."
        fs "hupall" > /dev/null
        ok "Done."
    else
        error "Originate failed: ${result}"
        error "Ensure user ${user_ext} is registered and the softphone is reachable."
        exit 1
    fi
}

# ─────────────────────────────────────────────────────────────
#  COMMAND: early <user_ext>
#  FS sends INVITE to <user_ext>@domain with early-media setup.
#  Uses a two-leg (loopback bridge) approach:
#    Leg-A: loopback/7780 → pre_answer + audio (inside FS)
#    Leg-B: bridge to softphone → the Leg-A early-media RTP
#           is forwarded to the softphone as the ringback stream
#
#  SIP flow:
#    FS → INVITE         → Softphone (rings)
#    FS ← 180/183        ← Softphone
#    FS plays audio on leg-A; RTP flows to softphone (early media)
#    Softphone user hears audio while the phone is still ringing.
#    Softphone answers → 200 OK → FS sends ACK → full call.
# ─────────────────────────────────────────────────────────────
cmd_early() {
    local user_ext="${1:-1000}"
    section "FS → Softphone ${user_ext}: INVITE + Early-Media (pre-answer audio)"
    check_container
    reload_xml

    local domain
    domain=$(get_domain)
    info "Domain: ${domain}"
    info "Building two-leg early-media originate..."
    info "Leg-A: loopback/7780 (pre_answer + tone playback)"
    info "Leg-B: sofia/internal/${user_ext}@${domain} (softphone)"

    # Two-leg approach:
    #   originate loopback/7780 &bridge(sofia/internal/1000@domain)
    # Loopback leg-A processes 7780: pre_answer → RTP open → playback
    # bridge() causes FS to call the softphone and connect RTP streams
    # The softphone hears the early-media audio from leg-A while ringing.
    local sofia_ep="sofia/internal/${user_ext}@${domain}"
    local cmd="bgapi originate {originate_timeout=${TIMEOUT},ignore_early_media=false,originate_caller_id_name=FS_EARLY_MEDIA,originate_caller_id_number=7780}loopback/7780/default &bridge(${sofia_ep})"

    info "Command: ${cmd}"
    local result
    result=$(fs "${cmd}")

    if echo "${result}" | grep -qE "Job-UUID|\+OK"; then
        ok "Early-media originate started: ${result}"
        echo ""
        info ">>> Your softphone (${user_ext}) should ring NOW <<<"
        info "    You should hear TONES while the phone is ringing (early-media)."
        info "    Answer the call to hear the post-answer IVR audio."
        echo ""
        info "Waiting ${TIMEOUT} s..."
        sleep "${TIMEOUT}" &
        wait $! 2>/dev/null || true
        fs "hupall" > /dev/null
        ok "Test complete. Check logs for [7780] markers."
        echo ""
        info "Log check:"
        docker exec "${CONTAINER}" \
            grep -E "\[7780\]|\[7782\]|pre_answer|PLAYBACK_START|PLAYBACK_STOP" \
                 /var/log/freeswitch/freeswitch.log 2>/dev/null | tail -20 || \
            warn "Could not read log (check:  docker exec ${CONTAINER} cat /var/log/freeswitch/freeswitch.log | tail -30)"
    else
        error "Originate failed: ${result}"
        error "Is user ${user_ext} registered?  Run: docker exec ${CONTAINER} fs_cli -x 'sofia status profile internal reg'"
        exit 1
    fi
}

# ─────────────────────────────────────────────────────────────
#  Dispatch
# ─────────────────────────────────────────────────────────────
COMMAND="${1:-loopback}"
shift || true

case "${COMMAND}" in
    loopback)  cmd_loopback ;;
    probe)     cmd_probe ;;
    call)      cmd_call "${1:-1000}" ;;
    early)     cmd_early "${1:-1000}" ;;
    status)    check_container; show_channels ;;
    hupall)    check_container; hupall_channels ;;
    *)
        echo "Usage: $0 [loopback|probe|call <ext>|early <ext>|status|hupall]"
        echo ""
        echo "  loopback    Self-test via loopback to ext 7780 (no softphone needed)"
        echo "  probe       Short loopback probe to ext 7782"
        echo "  call <ext>  FS sends INVITE to <ext>; plays audio on answer (default: 1000)"
        echo "  early <ext> FS sends INVITE to <ext> with early-media audio before answer"
        echo "  status      Show active channels"
        echo "  hupall      Hang up all channels"
        exit 1
        ;;
esac
