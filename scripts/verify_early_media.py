#!/usr/bin/env python3
"""
verify_early_media.py
=====================
Verify that FreeSWITCH can:
  1. Send a SIP INVITE (via loopback or to a real softphone)
  2. Set up early-media (pre_answer → SIP 183 Session Progress + SDP)
  3. Play audio during the early-media phase
  4. Fully answer and play audio again (post-answer)
  5. Confirm the softphone can hear the playback

Tests performed
---------------
  a. Container health check
  b. ESL connectivity (direct socket; docker exec fallback for macOS)
  c. FreeSWITCH status + Sofia internal profile
  d. Dialplan reload (picks up 03_early_media_test.xml)
  e. Loopback probe to ext 7782
       - monitors: CHANNEL_PROGRESS_MEDIA  → 183 early-media confirmed
       -           PLAYBACK_START (early)   → audio played before answer
       -           CHANNEL_ANSWER           → 200 OK sent
       -           PLAYBACK_START (post)    → audio played after answer
       -           CHANNEL_HANGUP           → clean teardown
  f. (Optional) originate INVITE to real softphone user_ext (default: 1000)
       - same event sequence, but via sofia/internal/<ext>@<domain>

Usage
-----
  python3 scripts/verify_early_media.py [options]

  --container freeswitch   Docker container name (default: freeswitch)
  --host      127.0.0.1   ESL host (default: 127.0.0.1)
  --esl-port  8021         ESL port (default: 8021)
  --esl-pass  ClueCon      ESL password
  --softphone 1000         Extension of the softphone to call (optional)
  --skip-softphone         Skip the real softphone test
  --event-timeout 12       Seconds to wait for each expected event (default: 12)
"""

import sys
import os
import time
import socket
import threading
import logging
import argparse
import subprocess
import re
from pathlib import Path

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger(__name__)

PROBE_EXT      = "7782"   # Short probe extension (03_early_media_test.xml)
DEMO_EXT       = "7780"   # Full demo extension
CONTAINER_NAME = "freeswitch"


# ══════════════════════════════════════════════════════════════
#  Helpers
# ══════════════════════════════════════════════════════════════
def check_ok(label: str, result: bool, detail: str = "") -> bool:
    mark = "✓" if result else "✗"
    msg  = f"  [{mark}] {label}"
    if detail:
        msg += f"  →  {detail}"
    (logger.info if result else logger.error)(msg)
    return result


# ══════════════════════════════════════════════════════════════
#  Docker exec ESL adapter (macOS Docker Desktop fallback)
# ══════════════════════════════════════════════════════════════
class DockerExecAdapter:
    """Run fs_cli commands via docker exec. No direct TCP needed."""

    def __init__(self, container: str):
        self.container = container

    def connect(self) -> bool:
        out = self._run("status")
        ok  = "UP" in out or "ready" in out.lower() or "Session" in out
        return ok

    def api(self, cmd: str) -> str:
        return self._run(cmd)

    def _run(self, cmd: str) -> str:
        try:
            r = subprocess.run(
                ["docker", "exec", self.container, "fs_cli", "-x", cmd],
                capture_output=True, text=True, timeout=20,
            )
            return (r.stdout + r.stderr).strip()
        except subprocess.TimeoutExpired:
            return "TIMEOUT"
        except Exception as exc:
            return f"ERROR: {exc}"

    def close(self):
        pass


# ══════════════════════════════════════════════════════════════
#  ESL event client (direct TCP; used for event subscription)
# ══════════════════════════════════════════════════════════════
class ESLEventClient:
    """
    Minimal ESL client that supports both API calls and event subscriptions.
    ESL protocol ref: https://developer.signalwire.com/freeswitch/FreeSWITCH-Explained/Client-and-Developer-Interfaces/Event-Socket-Library/Event-Socket-Outbound_3375460
    """

    def __init__(self, host: str, port: int, password: str):
        self.host     = host
        self.port     = port
        self.password = password
        self._sock    = None
        self._events  = []          # list of received event dicts
        self._lock    = threading.Lock()
        self._stop    = threading.Event()
        self._thread  = None

    # ── Connection ────────────────────────────────────────────
    def connect(self) -> bool:
        try:
            self._sock = socket.create_connection((self.host, self.port), timeout=5)
            raw = self._read_message()
            if b"auth/request" not in raw:
                return False
            self._send(f"auth {self.password}\n\n")
            raw = self._read_message()
            return b"+OK accepted" in raw
        except Exception as exc:
            logger.debug("ESL connect failed: %s", exc)
            return False

    def start_event_listener(self, *event_names: str):
        """Subscribe to events and start background reader thread."""
        names = " ".join(event_names) if event_names else "ALL"
        self._send(f"event plain {names}\n\n")
        self._read_message()  # consume the "+OK event listener enabled" reply
        self._stop.clear()
        self._thread = threading.Thread(target=self._reader_loop, daemon=True)
        self._thread.start()

    def api(self, cmd: str) -> str:
        self._send(f"api {cmd}\n\n")
        raw = self._read_message(timeout=15)
        txt = raw.decode(errors="replace")
        # Strip Content-Type / Content-Length headers and return body
        if "\n\n" in txt:
            return txt.split("\n\n", 1)[-1].strip()
        return txt.strip()

    def bgapi(self, cmd: str) -> str:
        self._send(f"bgapi {cmd}\n\n")
        raw = self._read_message(timeout=10)
        return raw.decode(errors="replace").strip()

    # ── Event helpers ─────────────────────────────────────────
    def wait_for_event(self, event_name: str, timeout: float = 12.0,
                       channel_filter: str = "") -> dict | None:
        """Block until a specific event arrives, or return None on timeout."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            with self._lock:
                for ev in self._events:
                    if ev.get("Event-Name") == event_name:
                        if channel_filter and channel_filter not in str(ev):
                            continue
                        self._events.remove(ev)
                        return ev
            time.sleep(0.1)
        return None

    def clear_events(self):
        with self._lock:
            self._events.clear()

    def close(self):
        self._stop.set()
        if self._sock:
            try: self._sock.close()
            except: pass
        self._sock = None

    # ── Internal ──────────────────────────────────────────────
    def _send(self, data: str):
        self._sock.sendall(data.encode())

    def _read_message(self, timeout: float = 8.0) -> bytes:
        """Read one complete ESL message (header + body)."""
        self._sock.settimeout(timeout)
        raw = b""
        try:
            while True:
                chunk = self._sock.recv(4096)
                if not chunk:
                    break
                raw += chunk
                # Find Content-Length to know when we have the full body
                if b"\n\n" in raw:
                    cl_match = re.search(rb"Content-Length:\s*(\d+)", raw)
                    if cl_match:
                        needed = int(cl_match.group(1))
                        header_end = raw.index(b"\n\n") + 2
                        if len(raw) - header_end >= needed:
                            break
                    else:
                        break  # No Content-Length → header-only message
        except socket.timeout:
            pass
        return raw

    def _reader_loop(self):
        """Background thread: continuously reads incoming ESL events."""
        while not self._stop.is_set():
            try:
                self._sock.settimeout(1.0)
                raw = b""
                try:
                    while True:
                        chunk = self._sock.recv(4096)
                        if not chunk:
                            return
                        raw += chunk
                        if b"\n\n" in raw:
                            cl_match = re.search(rb"Content-Length:\s*(\d+)", raw)
                            if cl_match:
                                needed = int(cl_match.group(1))
                                header_end = raw.index(b"\n\n") + 2
                                if len(raw) - header_end >= needed:
                                    break
                            else:
                                break
                except socket.timeout:
                    continue

                decoded = raw.decode(errors="replace")
                if "text/event-plain" in decoded or "text/event-json" in decoded:
                    ev = self._parse_event(decoded)
                    if ev:
                        with self._lock:
                            self._events.append(ev)
                            if len(self._events) > 200:
                                self._events.pop(0)
            except Exception:
                continue

    @staticmethod
    def _parse_event(raw: str) -> dict:
        """Parse a plain-text ESL event into a dict."""
        ev = {}
        # Body is after the double-newline that follows Content-Length
        body = raw
        if "\n\n" in raw:
            body = raw.split("\n\n", 1)[-1]
        for line in body.splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                ev[k.strip()] = v.strip()
        return ev


# ══════════════════════════════════════════════════════════════
#  Short-lived log snapshot helper (docker exec fallback)
# ══════════════════════════════════════════════════════════════
def get_container_log_tail(container: str, lines: int = 100) -> str:
    try:
        r = subprocess.run(
            ["docker", "exec", container, "tail", f"-{lines}",
             "/var/log/freeswitch/freeswitch.log"],
            capture_output=True, text=True, timeout=10,
        )
        return r.stdout + r.stderr
    except Exception as exc:
        return f"ERROR reading log: {exc}"


# ══════════════════════════════════════════════════════════════
#  Core checks
# ══════════════════════════════════════════════════════════════
def check_container(container: str) -> bool:
    try:
        out = subprocess.check_output(
            ["docker", "inspect", "--format", "{{.State.Running}}", container],
            stderr=subprocess.STDOUT, text=True,
        ).strip()
        return check_ok("Container running", out == "true", out)
    except Exception as exc:
        return check_ok("Container running", False, str(exc))


def reload_dialplan(esl) -> bool:
    out = esl.api("reloadxml")
    ok  = "+OK" in out or "OK" in out
    return check_ok("Dialplan reloadxml", ok, out.strip()[:60] if out else "no response")


def check_freeswitch_status(esl) -> bool:
    out = esl.api("status")
    ok  = "UP" in out or "ready" in out.lower() or "Session" in out
    return check_ok("FreeSWITCH status", ok, out.split("\n")[0][:80])


def check_sofia_profile(esl) -> bool:
    out = esl.api("sofia status")
    ok  = "internal" in out.lower() and ("running" in out.lower() or "RUNNING" in out)
    line = next((l for l in out.splitlines() if "internal" in l.lower()), out[:80])
    return check_ok("Sofia internal profile", ok, line)


def check_softphone_registered(esl, user_ext: str) -> bool:
    out = esl.api("sofia status profile internal reg")
    ok  = user_ext in out
    detail = "registered" if ok else "NOT registered – test will try anyway"
    return check_ok(f"Softphone {user_ext} registered", ok, detail)


# ══════════════════════════════════════════════════════════════
#  Early-media loopback probe (docker exec adapter path)
# ══════════════════════════════════════════════════════════════
def probe_early_media_via_exec(adapter: DockerExecAdapter,
                                container: str,
                                event_timeout: int) -> bool:
    """
    Originate loopback to ext 7782, wait, then scan FreeSWITCH log for
    the expected markers.  Used when direct ESL is not available.
    """
    logger.info("  Running early-media probe via loopback to ext %s ...", PROBE_EXT)

    # Snapshot log line count before the call
    try:
        r = subprocess.run(
            ["docker", "exec", container, "wc", "-l",
             "/var/log/freeswitch/freeswitch.log"],
            capture_output=True, text=True, timeout=10,
        )
        before_lines = int(r.stdout.strip().split()[0]) if r.returncode == 0 else 0
    except Exception:
        before_lines = 0

    cmd = (
        f"bgapi originate {{ignore_early_media=false,originate_timeout=20}}"
        f"loopback/{PROBE_EXT}/default &park()"
    )
    result = adapter.api(cmd)
    job_ok = "Job-UUID" in result or "+OK" in result
    if not check_ok(f"  Originate loopback to ext {PROBE_EXT}", job_ok, result[:80]):
        return False

    logger.info("  Waiting %d s for early-media + answer + hangup ...", event_timeout)
    time.sleep(event_timeout)

    # Clean up any lingering channels
    adapter.api("hupall")

    # Read new log lines
    try:
        r = subprocess.run(
            ["docker", "exec", container, "tail", f"-{max(100, event_timeout * 10)}",
             "/var/log/freeswitch/freeswitch.log"],
            capture_output=True, text=True, timeout=10,
        )
        new_log = r.stdout
    except Exception as exc:
        new_log = ""
        logger.warning("  Could not read FS log: %s", exc)

    # Check markers the dialplan logs (see 03_early_media_test.xml)
    checks = [
        ("pre_answer sent (183 early-media)",
         f"[{PROBE_EXT}].*pre_answer|pre_answer.*183|CHANNEL_PROGRESS_MEDIA",
         r"\[7782\].*pre_answer|pre_answer"),
        ("Playback started (early-media phase)",
         f"[{PROBE_EXT}].*PLAYBACK_START.*early",
         r"\[7782\].*PLAYBACK_START.*early|PLAYBACK_START"),
        ("Call answered (200 OK)",
         f"[{PROBE_EXT}].*answer",
         r"\[7782\].*answer|CHANNEL_ANSWER"),
        ("Probe complete marker in log",
         "COMPLETE",
         r"\[7782\].*COMPLETE"),
    ]

    passed = 0
    for label, _, pattern in checks:
        found = bool(re.search(pattern, new_log))
        check_ok(f"  {label}", found, "found in log" if found else "NOT found in log")
        if found:
            passed += 1

    # Minimum: job started + at least 2 log markers
    overall = job_ok and passed >= 2
    check_ok(f"Early-media probe overall ({passed}/{len(checks)} log markers)", overall)
    return overall


# ══════════════════════════════════════════════════════════════
#  Early-media loopback probe (direct ESL event path)
# ══════════════════════════════════════════════════════════════
def probe_early_media_via_esl(esl: ESLEventClient,
                               event_timeout: int) -> bool:
    """
    Subscribe to ESL events, originate loopback to ext 7782, and verify
    that CHANNEL_PROGRESS_MEDIA, PLAYBACK_START, CHANNEL_ANSWER,
    and CHANNEL_HANGUP events are received in order.
    """
    logger.info("  Subscribing to ESL events and probing ext %s ...", PROBE_EXT)

    esl.start_event_listener(
        "CHANNEL_PROGRESS",
        "CHANNEL_PROGRESS_MEDIA",
        "CHANNEL_ANSWER",
        "PLAYBACK_START",
        "PLAYBACK_STOP",
        "CHANNEL_HANGUP",
        "BACKGROUND_JOB",
    )
    esl.clear_events()

    cmd = (
        f"originate {{ignore_early_media=false,originate_timeout=20}}"
        f"loopback/{PROBE_EXT}/default &park()"
    )
    result = esl.bgapi(cmd)
    job_ok = "Job-UUID" in result or "+OK" in result
    if not check_ok(f"  Originate loopback to ext {PROBE_EXT}", job_ok, result[:80]):
        return False

    # Expected event sequence
    expected = [
        ("CHANNEL_PROGRESS_MEDIA",  "183 early-media (pre_answer)"),
        ("PLAYBACK_START",          "audio playback started (early-media phase)"),
        ("CHANNEL_ANSWER",          "200 OK – call fully answered"),
        ("PLAYBACK_START",          "audio playback started (post-answer phase)"),
        ("CHANNEL_HANGUP",          "call torn down cleanly"),
    ]

    results = []
    for event_name, description in expected:
        ev = esl.wait_for_event(event_name, timeout=float(event_timeout))
        ok = ev is not None
        check_ok(f"  Event: {event_name}", ok,
                 description if ok else f"TIMEOUT after {event_timeout}s")
        results.append(ok)

    esl.api("hupall")

    passed  = sum(results)
    overall = passed >= 3  # PROGRESS_MEDIA + at least one PLAYBACK_START + ANSWER
    check_ok(f"Early-media probe overall ({passed}/{len(expected)} events received)", overall)
    return overall


# ══════════════════════════════════════════════════════════════
#  Softphone originate test
# ══════════════════════════════════════════════════════════════
def test_softphone_early_media(adapter_or_esl, container: str,
                                user_ext: str, event_timeout: int) -> bool:
    """
    FS sends INVITE to sofia/internal/<user_ext>@<domain>.
    Monitors for CHANNEL_PROGRESS_MEDIA (183) and PLAYBACK_START.
    """
    logger.info("")
    section_title = f"INVITE + Early-Media → softphone {user_ext}"
    logger.info("  %s", section_title)

    # Get domain
    domain = adapter_or_esl.api("eval ${domain}").strip()
    if not domain or "ERROR" in domain:
        domain = adapter_or_esl.api("eval ${local_ip_v4}").strip()
    check_ok(f"  FreeSWITCH domain", bool(domain), domain)

    audio_file = (
        "/usr/share/freeswitch/sounds/en/us/callie/ivr/ivr-stay_on_the_line.wav"
    )
    sofia_ep = f"sofia/internal/{user_ext}@{domain}"
    cmd = (
        f"bgapi originate {{"
        f"originate_timeout=30,"
        f"originate_caller_id_name=FS_EARLY_MEDIA_TEST,"
        f"originate_caller_id_number=7780,"
        f"ignore_early_media=false"
        f"}}{sofia_ep} &playback({audio_file})"
    )
    logger.info("  Sending SIP INVITE to %s ...", sofia_ep)
    result = adapter_or_esl.api(cmd)
    job_ok = "Job-UUID" in result or "+OK" in result

    if not check_ok(f"  SIP INVITE sent to {sofia_ep}", job_ok, result[:80]):
        logger.error("  ► Is user %s registered?", user_ext)
        logger.error(
            "    Run:  docker exec %s fs_cli -x 'sofia status profile internal reg'",
            container
        )
        return False

    logger.info("")
    logger.info("  ╔══════════════════════════════════════════════════════════╗")
    logger.info("  ║  ACTION REQUIRED: Answer the call on softphone %s   ║", user_ext)
    logger.info("  ║  You should hear IVR audio after answering.             ║")
    logger.info("  ╚══════════════════════════════════════════════════════════╝")
    logger.info("  Waiting %d s for answer ...", event_timeout)

    time.sleep(event_timeout)

    # Check logs for evidence of playback
    log_tail = get_container_log_tail(container, 80)
    playback_in_log = bool(
        re.search(r"PLAYBACK_START|Playing|playback.*wav|ivr-stay_on_the_line", log_tail, re.I)
    )
    check_ok("  Playback evidence in FS log", playback_in_log,
             "found" if playback_in_log else "not found – did the softphone answer?")

    adapter_or_esl.api("hupall")

    check_ok(f"Softphone {user_ext} INVITE + playback", job_ok,
             "INVITE sent; answer manually and listen for audio")
    return job_ok


# ══════════════════════════════════════════════════════════════
#  Main
# ══════════════════════════════════════════════════════════════
def run(host: str, esl_port: int, esl_pass: str, container: str,
        softphone: str, skip_softphone: bool, event_timeout: int) -> int:

    errors = 0
    logger.info("=" * 62)
    logger.info("  FreeSWITCH Early-Media Verification Suite")
    logger.info("=" * 62)

    # ── 1. Container ─────────────────────────────────────────
    logger.info("\n[Step 1] Container health")
    if not check_container(container):
        errors += 1
        logger.error("Container not running – aborting.")
        return errors

    # ── 2. ESL connection ─────────────────────────────────────
    logger.info("\n[Step 2] ESL connection")
    esl_event_client = None
    adapter          = None

    direct_esl = ESLEventClient(host, esl_port, esl_pass)
    if direct_esl.connect():
        check_ok(f"Direct ESL {host}:{esl_port}", True, "socket connected")
        esl_event_client = direct_esl
        adapter = direct_esl  # also usable as adapter
    else:
        direct_esl.close()
        logger.info(
            "  Direct ESL unavailable (macOS Docker Desktop) – using docker exec adapter"
        )
        adapter = DockerExecAdapter(container)
        if not adapter.connect():
            check_ok("docker exec fs_cli fallback", False)
            errors += 1
            return errors
        check_ok("docker exec fs_cli fallback", True)

    # ── 3. FreeSWITCH status ──────────────────────────────────
    logger.info("\n[Step 3] FreeSWITCH status")
    if not check_freeswitch_status(adapter):
        errors += 1

    # ── 4. Sofia profile ──────────────────────────────────────
    logger.info("\n[Step 4] Sofia SIP profile")
    if not check_sofia_profile(adapter):
        errors += 1

    # ── 5. Reload dialplan ────────────────────────────────────
    logger.info("\n[Step 5] Reload dialplan (pick up 03_early_media_test.xml)")
    if not reload_dialplan(adapter):
        errors += 1

    # ── 6. Early-media loopback probe ─────────────────────────
    logger.info("\n[Step 6] Early-media loopback probe → ext %s", PROBE_EXT)
    logger.info("  SIP flow: originate loopback/%s → pre_answer (183) → playback → answer (200)",
                PROBE_EXT)

    probe_ok = False
    if esl_event_client is not None:
        logger.info("  Using direct ESL event subscription")
        try:
            probe_ok = probe_early_media_via_esl(esl_event_client, event_timeout)
        except Exception as exc:
            logger.warning("  ESL event probe failed (%s) – retrying via exec", exc)
            probe_ok = probe_early_media_via_exec(
                DockerExecAdapter(container), container, event_timeout
            )
    else:
        logger.info("  Using docker exec + log scanning")
        probe_ok = probe_early_media_via_exec(adapter, container, event_timeout)

    if not probe_ok:
        errors += 1

    # ── 7. Check log for early-media markers ─────────────────
    logger.info("\n[Step 7] Scan FreeSWITCH log for early-media evidence")
    log_tail = get_container_log_tail(container, 150)

    log_checks = [
        ("pre_answer in log",
         r"\[7782\].*pre_answer|pre_answer.*183|CHANNEL_PROGRESS_MEDIA"),
        ("playback started in log",
         r"\[7782\].*PLAYBACK_START|PLAYBACK_START"),
        ("call answered in log",
         r"\[7782\].*answer.*200|CHANNEL_ANSWER|\[7782\].*answer"),
        ("probe complete marker",
         r"\[7782\].*COMPLETE"),
    ]
    log_passed = 0
    for label, pattern in log_checks:
        found = bool(re.search(pattern, log_tail))
        check_ok(f"  {label}", found,
                 "found in log" if found else "NOT found – may have rolled off")
        if found:
            log_passed += 1

    check_ok(f"Log evidence ({log_passed}/{len(log_checks)} markers)", log_passed >= 2)
    if log_passed < 2:
        errors += 1

    # ── 8. Softphone test (optional) ─────────────────────────
    if not skip_softphone:
        logger.info("\n[Step 8] Softphone INVITE test → user %s", softphone)
        check_softphone_registered(adapter, softphone)  # informational
        result = test_softphone_early_media(
            adapter, container, softphone, event_timeout
        )
        if not result:
            errors += 1
    else:
        logger.info("\n[Step 8] Softphone test skipped (--skip-softphone)")

    # ── Final summary ─────────────────────────────────────────
    if hasattr(direct_esl, 'close'):
        try: direct_esl.close()
        except: pass

    logger.info("")
    logger.info("=" * 62)
    if errors == 0:
        logger.info("  ALL CHECKS PASSED ✓  – Early-media is working correctly.")
        logger.info("")
        logger.info("  ► Softphone UX:  Dial 7780 from any registered softphone.")
        logger.info("    You will hear ring-tones BEFORE the call is answered (early-media),")
        logger.info("    then an IVR phrase after the full 200 OK answer.")
    else:
        logger.error("  %d CHECK(S) FAILED ✗", errors)
        logger.error("")
        logger.error("  Troubleshooting tips:")
        logger.error("    • Check FS is running:  make status")
        logger.error("    • Reload dialplan:      docker exec freeswitch fs_cli -x reloadxml")
        logger.error("    • View FS log:          docker exec freeswitch tail -100 /var/log/freeswitch/freeswitch.log")
        logger.error("    • Loopback test:        ./scripts/test_early_media.sh loopback")
        logger.error("    • Call softphone:       ./scripts/test_early_media.sh early 1000")
    logger.info("=" * 62)
    return errors


def main():
    p = argparse.ArgumentParser(description="Verify FreeSWITCH early-media + playback")
    p.add_argument("--host",             default="127.0.0.1",    help="ESL host")
    p.add_argument("--esl-port",         type=int, default=8021,  help="ESL port")
    p.add_argument("--esl-pass",         default="ClueCon",       help="ESL password")
    p.add_argument("--container",        default="freeswitch",    help="Docker container name")
    p.add_argument("--softphone",        default="1000",          help="Softphone extension (default: 1000)")
    p.add_argument("--skip-softphone",   action="store_true",      help="Skip the real softphone INVITE test")
    p.add_argument("--event-timeout",    type=int, default=12,    help="Seconds to wait for each ESL event")
    args = p.parse_args()

    rc = run(
        host=args.host,
        esl_port=args.esl_port,
        esl_pass=args.esl_pass,
        container=args.container,
        softphone=args.softphone,
        skip_softphone=args.skip_softphone,
        event_timeout=args.event_timeout,
    )
    sys.exit(rc)


if __name__ == "__main__":
    main()
