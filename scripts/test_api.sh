#!/usr/bin/env bash
# =============================================================================
# test_api.sh — Test all HTTP API endpoints of the FreeSWITCH Notification API
#
# Usage:
#   ./scripts/test_api.sh                        # full test suite
#   ./scripts/test_api.sh health                 # GET /health only
#   ./scripts/test_api.sh regs                   # GET /registrations only
#   ./scripts/test_api.sh notify                 # POST /notify ext 1000
#   ./scripts/test_api.sh notify 2000            # POST /notify ext 2000
#   ./scripts/test_api.sh tts-notify             # POST /tts-notify ext 1000
#   ./scripts/test_api.sh tts-notify 2000 "msg"  # POST /tts-notify ext 2000
#   ./scripts/test_api.sh status <id>            # GET /notify/<callId>
# =============================================================================

set -euo pipefail

API_BASE="${API_BASE:-http://localhost:8080}"
EXT="${2:-1000}"

PASS=0
FAIL=0

# ── helpers ──────────────────────────────────────────────────────────────────
green()  { printf "\033[32m%s\033[0m\n" "$*"; }
red()    { printf "\033[31m%s\033[0m\n" "$*"; }
header() { echo ""; echo "══════════════════════════════════════════"; echo "  $*"; echo "══════════════════════════════════════════"; }

run_test() {
    local label="$1"; shift
    local expected_http="$1"; shift
    local method="$1"; shift
    local url="$1"; shift
    local body="${1:-}"

    local curl_args=(-s -o /tmp/api_body.json -w "%{http_code}" -X "$method" "$url")
    [[ -n "$body" ]] && curl_args+=(-H "Content-Type: application/json" -d "$body")

    local http_code
    http_code=$(curl "${curl_args[@]}" 2>/dev/null || echo "000")

    echo ""
    echo "  [$method $url]"
    [[ -n "$body" ]] && echo "  Body: $body"
    echo "  HTTP: $http_code"

    if [[ -s /tmp/api_body.json ]]; then
        python3 -m json.tool /tmp/api_body.json 2>/dev/null | sed 's/^/  /' || cat /tmp/api_body.json | sed 's/^/  /'
    fi

    if [[ "$http_code" == "$expected_http" ]]; then
        green "  ✓ PASS — $label"
        (( PASS++ )) || true
    else
        red   "  ✗ FAIL — $label (expected HTTP $expected_http, got $http_code)"
        (( FAIL++ )) || true
    fi
}

# ── individual tests ─────────────────────────────────────────────────────────

test_health() {
    header "GET /health"
    run_test "API and FreeSWITCH healthy" "200" "GET" "$API_BASE/health"

    # Validate FreeSWITCH field
    if python3 -c "
import json, sys
d = json.load(open('/tmp/api_body.json'))
sys.exit(0 if d.get('freeswitch') == 'ready' else 1)
" 2>/dev/null; then
        green "  ✓ PASS — freeswitch=ready"
        (( PASS++ )) || true
    else
        red   "  ✗ FAIL — freeswitch not ready"
        (( FAIL++ )) || true
    fi
}

test_registrations() {
    header "GET /registrations"
    run_test "registrations endpoint responds" "200" "GET" "$API_BASE/registrations"

    local count
    count=$(python3 -c "import json; print(json.load(open('/tmp/api_body.json'))['count'])" 2>/dev/null || echo "?")
    echo "  Registered extensions: $count"
    if [[ "$count" -gt 0 ]] 2>/dev/null; then
        green "  ✓ PASS — at least one extension registered"
        (( PASS++ )) || true
    else
        red   "  ✗ FAIL — no registered extensions (open Zoiper first)"
        (( FAIL++ )) || true
    fi
}

test_notify() {
    local ext="${1:-1000}"
    header "POST /notify  (extension $ext)"
    run_test "notify dispatched" "202" "POST" "$API_BASE/notify" "{\"extension\": \"$ext\"}"

    local call_id
    call_id=$(python3 -c "import json; print(json.load(open('/tmp/api_body.json')).get('callId',''))" 2>/dev/null || echo "")
    if [[ -n "$call_id" ]]; then
        green "  ✓ PASS — callId: $call_id"
        echo ""
        echo "  → Answer the call on Zoiper now."
        echo "    You should hear: \"Hello. I am OK. This is a test notification from FreeSWITCH.\""
        echo ""
        echo "  Waiting 12s for call to complete..."
        sleep 12
        echo ""
        echo "  ── FreeSWITCH log (last 30s) ──────────────────────────"
        docker logs freeswitch --since=30s 2>&1 \
            | grep -E "7785|PLAYBACK|notification\.wav|NORMAL_CLEARING|voice.notification" \
            | grep -v "signalwire\|curl" \
            | sed 's/^/  /' \
            || echo "  (no matching lines)"
        echo "  ───────────────────────────────────────────────────────"
    else
        red "  ✗ FAIL — no callId in response"
    fi
}

test_tts_notify() {
    local ext="${1:-1000}"
    local text="${2:-Hello. This is a TTS test from FreeSWITCH. Your message was delivered successfully.}"
    header "POST /tts-notify  (extension $ext)"
    run_test "tts-notify dispatched" "202" "POST" "$API_BASE/tts-notify" \
        "{\"extension\": \"$ext\", \"text\": \"$text\"}"

    local call_id
    call_id=$(python3 -c "import json; print(json.load(open('/tmp/api_body.json')).get('callId',''))" 2>/dev/null || echo "")
    local audio_file
    audio_file=$(python3 -c "import json; print(json.load(open('/tmp/api_body.json')).get('audioFile',''))" 2>/dev/null || echo "")
    if [[ -n "$call_id" ]]; then
        green "  ✓ PASS — callId: $call_id"
        echo "  → Audio file: $audio_file"
        echo ""
        echo "  → Answer the call on Zoiper now."
        echo "    You should hear TTS voice reading: \"$text\""
        echo ""
        echo "  Waiting 15s for call to complete..."
        sleep 15
        echo ""
        echo "  ── FreeSWITCH log (last 40s) ──────────────────────────"
        docker logs freeswitch --since=40s 2>&1 \
            | grep -E "7787|PLAYBACK|tts-|NORMAL_CLEARING|tts.voice" \
            | grep -v "signalwire\|curl" \
            | sed 's/^/  /' \
            || echo "  (no matching lines)"
        echo "  ───────────────────────────────────────────────────────"
    else
        red "  ✗ FAIL — no callId in response"
    fi
}

test_tts_bad_input() {
    header "POST /tts-notify — error: missing text"
    run_test "400 for missing text" "400" "POST" "$API_BASE/tts-notify" '{"extension": "1000"}'
}



test_notify_bad_input() {
    header "POST /notify — error: bad extension"
    run_test "400 for non-numeric extension" "400" "POST" "$API_BASE/notify" '{"extension": "abc"}'
}

test_status() {
    local call_id="${1:-}"
    if [[ -z "$call_id" ]]; then
        echo "Usage: $0 status <callId>"
        exit 1
    fi
    header "GET /notify/$call_id"
    run_test "status endpoint responds" "200" "GET" "$API_BASE/notify/$call_id"
}

# ── summary ───────────────────────────────────────────────────────────────────

print_summary() {
    echo ""
    echo "══════════════════════════════════════════"
    echo "  Test Summary"
    echo "══════════════════════════════════════════"
    echo "  Total:  $(( PASS + FAIL ))"
    green "  Passed: $PASS"
    [[ $FAIL -gt 0 ]] && red "  Failed: $FAIL" || echo "  Failed: 0"
    echo ""
    [[ $FAIL -eq 0 ]] && green "  ALL TESTS PASSED ✓" || red "  SOME TESTS FAILED ✗"
    echo ""
}

# ── dispatch ──────────────────────────────────────────────────────────────────

echo ""
echo "FreeSWITCH Notification API Test Suite"
echo "Target: $API_BASE"

CMD="${1:-all}"

case "$CMD" in
    health)      test_health ;;
    regs)        test_registrations ;;
    notify)      test_notify "$EXT" ;;
    tts-notify)  test_tts_notify "$EXT" "${3:-}" ;;
    status)      test_status "${2:-}" ;;
    all)
        test_health
        test_registrations
        test_notify_not_registered
        test_notify_bad_input
        test_tts_bad_input
        test_notify "$EXT"
        test_tts_notify "$EXT"
        ;;
    *)
        echo "Unknown command: $CMD"
        echo "Usage: $0 [health|regs|notify [EXT]|tts-notify [EXT] [TEXT]|status <callId>|all]"
        exit 1
        ;;
esac

print_summary
exit $FAIL
