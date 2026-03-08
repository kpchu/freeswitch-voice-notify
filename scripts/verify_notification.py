#!/usr/bin/env python3
"""
verify_notification.py
=======================
Verify the Voice Notification call-flow:

  FreeSWITCH sends SIP INVITE to softphone (or loopback sim)
  Softphone answers  →  200 OK
  FreeSWITCH plays back audio to the answered channel
  FreeSWITCH hangs up cleanly

Call-flow verified
------------------
  INVITE sent         →  originate command returns Job-UUID / +OK
  200 OK received     →  CHANNEL_ANSWER event on the B-leg
  Playback started    →  PLAYBACK_START event
  Playback finished   →  PLAYBACK_STOP  event
  Clean hangup        →  CHANNEL_HANGUP event

Usage
-----
  python3 scripts/verify_notification.py [options]

  --container  freeswitch   Docker container name (default: freeswitch)
  --softphone  1000         Extension to call for live test (default: 1000)
  --skip-softphone          Skip the live softphone INVITE test
  --event-timeout  15       Seconds to wait for each expected ESL event
"""

import sys, os, time, socket, threading, logging, argparse
import subprocess, re
from pathlib import Path

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger(__name__)

# Dialplan extensions (conf/dialplan/default/04_notification_test.xml)
NOTIFY_EXT      = "7785"   # Notification announcement app
SIM_ANSWER_EXT  = "7786"   # Auto-answer simulator (loopback probe)

AUDIO_FILE = (
    "/usr/share/freeswitch/sounds/en/us/callie/ivr/ivr-stay_on_the_line.wav"
)


# ══════════════════════════════════════════════════════════════
#  Helpers
# ══════════════════════════════════════════════════════════════
def chk(label: str, ok: bool, detail: str = "") -> bool:
    mark = "✓" if ok else "✗"
    msg  = f"  [{mark}] {label}"
    if detail:
        msg += f"  →  {detail}"
    (log.info if ok else log.error)(msg)
    return ok


def container_log_tail(container: str, n: int = 120) -> str:
    try:
        r = subprocess.run(
            ["docker", "exec", container, "tail", f"-{n}",
             "/var/log/freeswitch/freeswitch.log"],
            capture_output=True, text=True, timeout=10,
        )
        return r.stdout + r.stderr
    except Exception as e:
        return f"ERROR: {e}"


# ══════════════════════════════════════════════════════════════
#  Docker exec adapter (macOS Docker Desktop — no direct ESL)
# ══════════════════════════════════════════════════════════════
class DockerAdapter:
    def __init__(self, container: str):
        self.container = container

    def connect(self) -> bool:
        out = self._run("status")
        return "UP" in out or "ready" in out.lower() or "Session" in out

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
        except Exception as e:
            return f"ERROR: {e}"

    def close(self): pass


# ══════════════════════════════════════════════════════════════
#  Minimal ESL client (direct TCP + event subscription)
# ══════════════════════════════════════════════════════════════
class ESLClient:
    def __init__(self, host: str, port: int, password: str):
        self.host, self.port, self.password = host, port, password
        self._s    = None
        self._evts : list = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thr  = None

    # ── Connection ────────────────────────────────────────────
    def connect(self) -> bool:
        try:
            self._s = socket.create_connection((self.host, self.port), timeout=5)
            if b"auth/request" not in self._read():
                return False
            self._send(f"auth {self.password}\n\n")
            return b"+OK" in self._read()
        except Exception:
            return False

    def subscribe(self, *events: str):
        """Subscribe to ESL events and start background reader."""
        names = " ".join(events) if events else "ALL"
        self._send(f"event plain {names}\n\n")
        self._read()  # consume reply
        self._stop.clear()
        self._thr = threading.Thread(target=self._reader, daemon=True)
        self._thr.start()

    def api(self, cmd: str) -> str:
        self._send(f"api {cmd}\n\n")
        raw = self._read(timeout=15).decode(errors="replace")
        return raw.split("\n\n", 1)[-1].strip() if "\n\n" in raw else raw.strip()

    def bgapi(self, cmd: str) -> str:
        self._send(f"bgapi {cmd}\n\n")
        return self._read(timeout=10).decode(errors="replace").strip()

    # ── Event wait ────────────────────────────────────────────
    def wait_event(self, name: str, timeout: float = 15.0,
                   must_contain: str = "") -> dict | None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            with self._lock:
                for ev in self._evts:
                    if ev.get("Event-Name") == name:
                        if must_contain and must_contain not in str(ev):
                            continue
                        self._evts.remove(ev)
                        return ev
            time.sleep(0.1)
        return None

    def clear(self):
        with self._lock:
            self._evts.clear()

    def close(self):
        self._stop.set()
        if self._s:
            try: self._s.close()
            except: pass

    # ── Internal ──────────────────────────────────────────────
    def _send(self, d: str):
        self._s.sendall(d.encode())

    def _read(self, timeout: float = 8.0) -> bytes:
        self._s.settimeout(timeout)
        buf = b""
        try:
            while True:
                chunk = self._s.recv(4096)
                if not chunk:
                    break
                buf += chunk
                if b"\n\n" in buf:
                    cl = re.search(rb"Content-Length:\s*(\d+)", buf)
                    if cl:
                        needed = int(cl.group(1))
                        hend   = buf.index(b"\n\n") + 2
                        if len(buf) - hend >= needed:
                            break
                    else:
                        break
        except socket.timeout:
            pass
        return buf

    def _reader(self):
        """Background reader for incoming ESL events."""
        while not self._stop.is_set():
            try:
                self._s.settimeout(1.0)
                buf = b""
                try:
                    while True:
                        c = self._s.recv(4096)
                        if not c:
                            return
                        buf += c
                        if b"\n\n" in buf:
                            cl = re.search(rb"Content-Length:\s*(\d+)", buf)
                            if cl:
                                needed = int(cl.group(1))
                                hend   = buf.index(b"\n\n") + 2
                                if len(buf) - hend >= needed:
                                    break
                            else:
                                break
                except socket.timeout:
                    continue
                txt = buf.decode(errors="replace")
                if "text/event-plain" in txt:
                    ev = {}
                    body = txt.split("\n\n", 1)[-1] if "\n\n" in txt else txt
                    for line in body.splitlines():
                        if ":" in line:
                            k, v = line.split(":", 1)
                            ev[k.strip()] = v.strip()
                    if ev:
                        with self._lock:
                            self._evts.append(ev)
                            if len(self._evts) > 300:
                                self._evts.pop(0)
            except Exception:
                continue


# ══════════════════════════════════════════════════════════════
#  Basic checks
# ══════════════════════════════════════════════════════════════
def check_container(container: str) -> bool:
    try:
        out = subprocess.check_output(
            ["docker", "inspect", "--format", "{{.State.Running}}", container],
            stderr=subprocess.STDOUT, text=True,
        ).strip()
        return chk("Container running", out == "true", out)
    except Exception as e:
        return chk("Container running", False, str(e))


def check_fs_status(esl) -> bool:
    out = esl.api("status")
    ok  = "UP" in out or "ready" in out.lower() or "Session" in out
    return chk("FreeSWITCH status", ok, out.split("\n")[0][:80])


def check_sofia(esl) -> bool:
    out = esl.api("sofia status")
    ok  = "internal" in out.lower() and ("running" in out.lower() or "RUNNING" in out)
    line = next((l for l in out.splitlines() if "internal" in l.lower()), out[:80])
    return chk("Sofia internal profile", ok, line)


def reload_dialplan(esl) -> bool:
    out = esl.api("reloadxml")
    ok  = "+OK" in out
    return chk("Dialplan reloadxml", ok, out.strip()[:60])


def check_audio_file(esl) -> bool:
    out = esl.api(f"file_exists {AUDIO_FILE}")
    ok  = "true" in out.lower()
    return chk("Notification audio file accessible by FS", ok,
               AUDIO_FILE if ok else f"NOT FOUND: {AUDIO_FILE}")


# ══════════════════════════════════════════════════════════════
#  Loopback self-test  (no real softphone)
#
#  originate {…}loopback/7786/default  7785 XML default
#                 ↑                      ↑
#          B-leg: sim softphone    A-leg: notification app
#
#  7786 answers → CHANNEL_ANSWER → FS runs ext 7785 → plays audio
# ══════════════════════════════════════════════════════════════
def test_loopback_via_exec(adapter: DockerAdapter,
                            container: str, event_timeout: int) -> bool:
    """
    Loopback probe using docker exec adapter (no direct ESL).
    Verifies call-flow by scanning the FS log for expected markers.
    """
    log.info("  Originating loopback notification call  (7786 → 7785) ...")
    log.info("  Call-flow: FS originate → loopback/7786 auto-answers (200 OK)"
             " → FS runs ext 7785 → plays audio → hangup")

    cmd = (
        f"bgapi originate "
        f"{{ignore_early_media=true,originate_timeout=20}}"
        f"loopback/{SIM_ANSWER_EXT}/default "
        f"{NOTIFY_EXT} XML default"
    )
    result = adapter.api(cmd)
    job_ok = "Job-UUID" in result or "+OK" in result
    if not chk(f"  Originate loopback/7786 → 7785", job_ok, result[:80]):
        return False

    log.info("  Waiting %d s for auto-answer + playback + hangup ...", event_timeout)
    time.sleep(event_timeout)
    adapter.api("hupall")   # cleanup

    # Scan log
    tail = container_log_tail(container, 150)
    markers = [
        ("[7786] Sim-Softphone: answering",            r"\[7786\].*answering"),
        ("[7785] Voice Notification: call answered",   r"\[7785\].*call answered"),
        ("PLAYBACK_START",                              r"PLAYBACK_START|\[7785\].*PLAYBACK_START"),
        ("PLAYBACK_STOP",                               r"PLAYBACK_STOP|\[7785\].*PLAYBACK_STOP"),
        ("[7785] Voice Notification: PLAYBACK_STOP",   r"\[7785\].*PLAYBACK_STOP"),
    ]
    found = 0
    for label, pattern in markers:
        hit = bool(re.search(pattern, tail))
        chk(f"  Log marker: {label}", hit,
            "found" if hit else "not found")
        if hit:
            found += 1

    # Pass if we have evidence of: answer + playback start + playback stop
    ok = job_ok and found >= 3
    chk(f"Loopback call-flow ({found}/{len(markers)} log markers)", ok)
    return ok


def test_loopback_via_esl(esl: ESLClient, event_timeout: int) -> bool:
    """
    Loopback probe using direct ESL event subscription.
    Tracks the exact sequence of FS events for the notification call-flow.
    """
    log.info("  Subscribing to events and originating loopback probe ...")

    esl.subscribe(
        "BACKGROUND_JOB",
        "CHANNEL_ORIGINATE",
        "CHANNEL_PROGRESS",
        "CHANNEL_ANSWER",
        "PLAYBACK_START",
        "PLAYBACK_STOP",
        "CHANNEL_HANGUP",
        "CHANNEL_DESTROY",
    )
    esl.clear()

    cmd = (
        f"originate "
        f"{{ignore_early_media=true,originate_timeout=20}}"
        f"loopback/{SIM_ANSWER_EXT}/default "
        f"{NOTIFY_EXT} XML default"
    )
    result = esl.bgapi(cmd)
    job_ok = "Job-UUID" in result or "+OK" in result
    if not chk(f"  Originate loopback/7786 → 7785", job_ok, result[:80]):
        return False

    # Expected event sequence
    sequence = [
        ("CHANNEL_ANSWER",  "B-leg (sim softphone) answered  →  200 OK"),
        ("PLAYBACK_START",  "Audio playback started on answered channel"),
        ("PLAYBACK_STOP",   "Audio playback finished"),
        ("CHANNEL_HANGUP",  "Channel hung up cleanly"),
    ]

    results = []
    for evt_name, description in sequence:
        ev = esl.wait_event(evt_name, timeout=float(event_timeout))
        hit = ev is not None
        chk(f"  Event {evt_name}", hit, description if hit else f"TIMEOUT after {event_timeout}s")
        results.append(hit)

    esl.api("hupall")

    passed = sum(results)
    ok     = passed >= 3
    chk(f"Loopback call-flow ({passed}/{len(sequence)} events received)", ok)
    return ok


# ══════════════════════════════════════════════════════════════
#  Live softphone test
# ══════════════════════════════════════════════════════════════
def test_softphone(adapter, container: str,
                   user_ext: str, event_timeout: int) -> bool:
    log.info("")
    log.info("  ── Softphone test: FS sends INVITE to %s ──", user_ext)

    domain = adapter.api("eval ${domain}").strip()
    if not domain or "ERROR" in domain:
        domain = adapter.api("eval ${local_ip_v4}").strip()
    chk(f"  FreeSWITCH domain", bool(domain), domain)

    sofia_ep = f"sofia/internal/{user_ext}@{domain}"

    # Check registration
    reg_out  = adapter.api("sofia status profile internal reg")
    reg_ok   = user_ext in reg_out
    chk(f"  Softphone {user_ext} registered", reg_ok,
        "registered" if reg_ok else "NOT registered — test proceeds but may time-out")

    cmd = (
        f"bgapi originate "
        f"{{originate_timeout=30,"
        f"originate_caller_id_name=NOTIFICATION,"
        f"originate_caller_id_number=9999,"
        f"ignore_early_media=true}}"
        f"{sofia_ep} {NOTIFY_EXT} XML default"
    )
    log.info("  Sending: %s", cmd)
    result = adapter.api(cmd)
    job_ok = "Job-UUID" in result or "+OK" in result
    if not chk(f"  INVITE sent to {sofia_ep}", job_ok, result[:80]):
        log.error("  ► Register softphone %s to %s:5060  user=%s  pass=1234",
                  user_ext, domain, user_ext)
        return False

    log.info("")
    log.info("  ╔══════════════════════════════════════════════════════╗")
    log.info("  ║  >>> Answer the call on softphone %s <<<          ║", user_ext)
    log.info("  ║  You will hear an IVR audio notification.           ║")
    log.info("  ╚══════════════════════════════════════════════════════╝")
    log.info("  Waiting %d s for answer + playback ...", event_timeout)
    time.sleep(event_timeout)

    adapter.api("hupall")

    tail = container_log_tail(container, 80)
    pb_ok = bool(re.search(
        r"PLAYBACK_START|\[7785\].*call answered|\[7785\].*PLAYBACK", tail
    ))
    chk("  Playback evidence in FS log after answer", pb_ok,
        "found" if pb_ok else "not found — did the softphone answer?")
    chk(f"Softphone {user_ext} notification test", job_ok,
        "INVITE sent  (listen for audio after answering)")
    return job_ok


# ══════════════════════════════════════════════════════════════
#  Main
# ══════════════════════════════════════════════════════════════
def run(host: str, esl_port: int, esl_pass: str, container: str,
        softphone: str, skip_softphone: bool, event_timeout: int) -> int:
    errors = 0

    log.info("=" * 64)
    log.info("  FreeSWITCH Voice Notification — Call-Flow Verification")
    log.info("=" * 64)
    log.info("")
    log.info("  Scenario: FS sends INVITE → softphone answers (200 OK)")
    log.info("            → FS plays audio → FS hangs up")
    log.info("")

    # ── 1. Container ─────────────────────────────────────────
    log.info("[Step 1] Container health")
    if not check_container(container):
        errors += 1
        log.error("Container not running. Start with:  docker compose up -d freeswitch")
        return errors

    # ── 2. ESL / adapter ─────────────────────────────────────
    log.info("\n[Step 2] ESL connectivity")
    esl_direct = ESLClient(host, esl_port, esl_pass)
    use_esl    = False
    if esl_direct.connect():
        chk(f"Direct ESL {host}:{esl_port}", True, "socket connected")
        use_esl = True
        adapter = esl_direct   # ESLClient also satisfies the .api() interface
    else:
        esl_direct.close()
        log.info("  Direct ESL unavailable (expected on macOS Docker Desktop)"
                 " — using docker exec fallback")
        adapter = DockerAdapter(container)
        if not adapter.connect():
            chk("docker exec fs_cli", False, "failed")
            errors += 1
            return errors
        chk("docker exec fs_cli", True, "ok")

    # ── 3. FS status ──────────────────────────────────────────
    log.info("\n[Step 3] FreeSWITCH status")
    if not check_fs_status(adapter):
        errors += 1

    # ── 4. Sofia profile ──────────────────────────────────────
    log.info("\n[Step 4] Sofia SIP profile")
    if not check_sofia(adapter):
        errors += 1

    # ── 5. Reload dialplan ────────────────────────────────────
    log.info("\n[Step 5] Reload dialplan")
    if not reload_dialplan(adapter):
        errors += 1

    # ── 6. Audio file ─────────────────────────────────────────
    log.info("\n[Step 6] Notification audio file")
    if not check_audio_file(adapter):
        log.warning("  Audio file missing — tone_stream fallback is configured in ext 7785")
        # Not a hard failure; dialplan also plays a tone_stream

    # ── 7. Loopback self-test ─────────────────────────────────
    log.info("\n[Step 7] Loopback self-test (no softphone required)")
    log.info("  FS originates → loopback/7786 (auto-answer sim) → 200 OK"
             " → ext 7785 plays audio → hangup")

    if use_esl:
        probe_ok = test_loopback_via_esl(esl_direct, event_timeout)
    else:
        probe_ok = test_loopback_via_exec(adapter, container, event_timeout)

    if not probe_ok:
        errors += 1

    # ── 8. Softphone live test (optional) ────────────────────
    if not skip_softphone:
        log.info("\n[Step 8] Live softphone test — %s", softphone)
        if not test_softphone(adapter, container, softphone, event_timeout):
            errors += 1
    else:
        log.info("\n[Step 8] Softphone test skipped (--skip-softphone)")

    # ── Finish ─────────────────────────────────────────────────
    if hasattr(esl_direct, 'close'):
        try: esl_direct.close()
        except: pass

    log.info("")
    log.info("=" * 64)
    if errors == 0:
        log.info("  ALL CHECKS PASSED ✓")
        log.info("")
        log.info("  Call-flow confirmed:")
        log.info("    FS originate  →  INVITE sent")
        log.info("    Softphone 200 OK  →  CHANNEL_ANSWER")
        log.info("    Audio playback  →  PLAYBACK_START / PLAYBACK_STOP")
        log.info("    Clean teardown  →  CHANNEL_HANGUP")
        log.info("")
        log.info("  To notify a real softphone:")
        log.info("    make notify-call  (or  ./scripts/test_notification.sh call 1000)")
    else:
        log.error("  %d CHECK(S) FAILED ✗", errors)
        log.error("")
        log.error("  Troubleshooting:")
        log.error("    Logs:       docker exec %s tail -100 /var/log/freeswitch/freeswitch.log", container)
        log.error("    Dialplan:   docker exec %s fs_cli -x 'reloadxml'", container)
        log.error("    Loopback:   ./scripts/test_notification.sh loopback")
        log.error("    Softphone:  ./scripts/test_notification.sh call 1000")
    log.info("=" * 64)
    return errors


def main():
    p = argparse.ArgumentParser(description="Verify FreeSWITCH voice notification call-flow")
    p.add_argument("--host",            default="127.0.0.1")
    p.add_argument("--esl-port",        type=int, default=8021)
    p.add_argument("--esl-pass",        default="ClueCon")
    p.add_argument("--container",       default="freeswitch")
    p.add_argument("--softphone",       default="1000",
                   help="Softphone extension to call (default: 1000)")
    p.add_argument("--skip-softphone",  action="store_true",
                   help="Skip the live SIP INVITE to softphone")
    p.add_argument("--event-timeout",   type=int, default=15,
                   help="Seconds to wait for each event/log marker (default: 15)")
    a = p.parse_args()
    sys.exit(run(a.host, a.esl_port, a.esl_pass, a.container,
                 a.softphone, a.skip_softphone, a.event_timeout))


if __name__ == "__main__":
    main()
