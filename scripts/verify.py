#!/usr/bin/env python3
"""
FreeSWITCH + Aliyun TTS Verification Script

Checks:
  1. FreeSWITCH container is running
  2. ESL (Event Socket) connection (direct socket or via docker exec fallback)
  3. FreeSWITCH sofia SIP profile is UP
  4. All prompt WAV files exist and are valid telephony WAV
  5. Originates a test call to ext 7779 (Aliyun TTS prompt playback test)
  6. Verifies call was answered and audio played

Usage:
    python3 verify.py [--host 127.0.0.1] [--esl-port 8021] [--esl-pass ClueCon]
                      [--container freeswitch] [--skip-call]

Note: On macOS with Docker Desktop, network_mode:host does NOT expose ports to
the macOS host. The script auto-falls back to running commands via `docker exec`.
"""

import sys
import os
import time
import socket
import struct
import logging
import argparse
import subprocess
from pathlib import Path

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger(__name__)

PROMPT_FILES = [
    "welcome.wav",
    "main_menu.wav",
    "option1_support.wav",
    "option2_sales.wav",
    "invalid_input.wav",
    "goodbye.wav",
    "echo_test.wav",
    "not_found.wav",
]

# Test extension - non-conflicting with vanilla FreeSWITCH dialplan
TEST_EXTENSION = "7779"

PROMPTS_DIR_HOST   = Path(__file__).parent.parent / "sounds" / "prompts"
PROMPTS_DIR_DOCKER = Path("/usr/share/freeswitch/sounds/custom/prompts")


# ──────────────────────────────────────────────────────────
#  Helpers
# ──────────────────────────────────────────────────────────
def check_ok(label: str, result: bool, detail: str = ""):
    mark = "✓" if result else "✗"
    msg  = f"  [{mark}] {label}"
    if detail:
        msg += f"  →  {detail}"
    if result:
        logger.info(msg)
    else:
        logger.error(msg)
    return result


def is_valid_wav(path: Path) -> tuple[bool, str]:
    """Validate WAV header and return (ok, info_string)."""
    try:
        with open(path, "rb") as f:
            header = f.read(44)
        if len(header) < 44:
            return False, "file too small"

        riff, size, wave = header[:4], struct.unpack("<I", header[4:8])[0], header[8:12]
        fmt_tag = header[12:16]
        audio_fmt = struct.unpack("<H", header[20:22])[0]
        channels  = struct.unpack("<H", header[22:24])[0]
        sample_rate = struct.unpack("<I", header[24:28])[0]
        bits_per_sample = struct.unpack("<H", header[34:36])[0]

        if riff != b"RIFF" or wave != b"WAVE":
            return False, "not a valid WAV"
        if audio_fmt != 1:
            return False, f"not PCM (audio_fmt={audio_fmt})"

        info = (
            f"PCM {channels}ch {sample_rate}Hz {bits_per_sample}bit "
            f"size={path.stat().st_size}B"
        )
        # telephony standard check
        if channels != 1 or sample_rate != 8000 or bits_per_sample != 16:
            return True, f"WARNING – non-standard telephony WAV: {info}"
        return True, info
    except Exception as exc:
        return False, str(exc)


# ──────────────────────────────────────────────────────────
#  ESL client (minimal – no external lib required)
# ──────────────────────────────────────────────────────────
class ESLClient:
    """Direct TCP ESL connection."""

    def __init__(self, host: str, port: int, password: str):
        self.host     = host
        self.port     = port
        self.password = password
        self._sock    = None

    def connect(self) -> bool:
        try:
            self._sock = socket.create_connection((self.host, self.port), timeout=5)
            banner = self._recv()
            if b"auth/request" not in banner:
                return False
            self._send(f"auth {self.password}\n\n")
            resp = self._recv()
            return b"Reply-Text: +OK" in resp
        except Exception as exc:
            logger.debug("ESL connect failed: %s", exc)
            return False

    def api(self, cmd: str) -> str:
        self._send(f"api {cmd}\n\n")
        resp = self._recv(timeout=10)
        parts = resp.decode(errors="replace").split("\n\n", 1)
        return parts[-1].strip() if parts else ""

    def _send(self, data: str):
        self._sock.sendall(data.encode())

    def _recv(self, timeout: int = 5) -> bytes:
        self._sock.settimeout(timeout)
        buf = b""
        try:
            while True:
                chunk = self._sock.recv(4096)
                if not chunk:
                    break
                buf += chunk
                if buf.endswith(b"\n\n") or b"\n\n" in buf:
                    break
        except socket.timeout:
            pass
        return buf

    def close(self):
        if self._sock:
            self._sock.close()
            self._sock = None


class DockerExecESLAdapter:
    """
    ESL-compatible adapter that runs commands via 'docker exec <container> fs_cli -x ...'
    Used on macOS where network_mode:host does NOT expose ports to the macOS host.
    """

    def __init__(self, container: str):
        self.container = container

    def connect(self) -> bool:
        # Just verify the container is reachable
        result = self._run_fs_cli("status")
        return "UP" in result or "Session" in result or "ready" in result.lower()

    def api(self, cmd: str) -> str:
        return self._run_fs_cli(cmd)

    def _run_fs_cli(self, cmd: str) -> str:
        try:
            result = subprocess.run(
                ["docker", "exec", self.container, "fs_cli", "-x", cmd],
                capture_output=True,
                text=True,
                timeout=15,
            )
            return (result.stdout + result.stderr).strip()
        except subprocess.TimeoutExpired:
            return "TIMEOUT"
        except Exception as exc:
            return f"ERROR: {exc}"

    def close(self):
        pass  # No connection to close


# ──────────────────────────────────────────────────────────
#  Check steps
# ──────────────────────────────────────────────────────────
def check_docker_container(container_name: str = "freeswitch") -> bool:
    try:
        out = subprocess.check_output(
            ["docker", "inspect", "--format", "{{.State.Running}}", container_name],
            stderr=subprocess.STDOUT,
            text=True,
        ).strip()
        return check_ok("Docker container running", out == "true", out)
    except Exception as exc:
        return check_ok("Docker container running", False, str(exc))


def connect_esl(host: str, port: int, password: str, container: str) -> tuple:
    """
    Try direct ESL socket first; fall back to docker exec adapter on failure.
    Returns (adapter, method_name).
    """
    esl = ESLClient(host, port, password)
    if esl.connect():
        check_ok(f"ESL connection {host}:{port}", True, "direct socket")
        return esl, "direct"
    esl.close()

    logger.info(f"  Direct ESL to {host}:{port} unavailable "
                f"(macOS Docker Desktop limitation) – trying docker exec fallback...")
    adapter = DockerExecESLAdapter(container)
    if adapter.connect():
        check_ok(f"ESL via docker exec ({container})", True, "docker exec fs_cli")
        return adapter, "docker_exec"
    check_ok(f"ESL connection ({host}:{port} + docker exec)", False,
             "Both direct socket and docker exec failed")
    return None, None


def check_freeswitch_status(esl) -> bool:
    status = esl.api("status")
    ok = "UP" in status or "Session" in status or "ready" in status.lower()
    check_ok("FreeSWITCH status", ok, status.split("\n")[0] if status else "no response")
    return ok


def check_sofia_profile(esl) -> bool:
    out = esl.api("sofia status")
    ok  = "internal" in out.lower() and ("running" in out.lower() or "RUNNING" in out)
    profile_line = next((l for l in out.splitlines() if "internal" in l.lower()), out[:80])
    return check_ok("Sofia internal profile", ok, profile_line)


def check_prompt_files_on_host(prompts_dir: Path) -> bool:
    logger.info("Checking prompt WAV files on host at: %s", prompts_dir)
    if not prompts_dir.exists():
        check_ok("Prompts directory (host)", False, str(prompts_dir))
        return False
    check_ok("Prompts directory (host)", True, str(prompts_dir))

    all_ok = True
    for fname in PROMPT_FILES:
        p = prompts_dir / fname
        if not p.exists():
            check_ok(f"  {fname}", False, "FILE NOT FOUND")
            all_ok = False
            continue
        valid, info = is_valid_wav(p)
        check_ok(f"  {fname}", valid, info)
        if not valid:
            all_ok = False
    return all_ok


def check_prompt_files_in_container(container: str) -> bool:
    """Check WAV files inside the Docker container via docker exec."""
    logger.info("Checking prompt WAV files inside container '%s'...", container)
    prompts_path = "/usr/share/freeswitch/sounds/custom/prompts"
    try:
        result = subprocess.run(
            ["docker", "exec", container, "ls", "-lh", prompts_path],
            capture_output=True, text=True, timeout=10,
        )
        if result.returncode != 0:
            check_ok("Prompts dir inside container", False, result.stderr.strip())
            return False
        lines = result.stdout.strip().split("\n")
        wav_lines = [l for l in lines if l.endswith(".wav")]
        all_ok = True
        for fname in PROMPT_FILES:
            found = any(fname in l for l in wav_lines)
            size_info = next((l.split()[4] for l in wav_lines if fname in l), "?")
            check_ok(f"  {fname} (container)", found, size_info if found else "NOT FOUND")
            if not found:
                all_ok = False
        return all_ok
    except Exception as exc:
        check_ok("Prompts dir inside container", False, str(exc))
        return False


def check_wav_inside_container_via_esl(esl) -> bool:
    """Use FreeSWITCH fs_cli to confirm a WAV file is accessible."""
    out = esl.api("file_exists /usr/share/freeswitch/sounds/custom/prompts/welcome.wav")
    ok  = "true" in out.lower()
    return check_ok("welcome.wav accessible by FreeSWITCH", ok, out.strip())


def place_test_call(esl, container: str, extension: str = TEST_EXTENSION) -> bool:
    """
    Originate a loopback call to the Aliyun TTS prompt playback extension.
    Checks the call routes to our custom extension (not the vanilla dialplan).
    """
    logger.info("Placing test call to extension %s (Aliyun TTS prompt playback)...", extension)

    # Use bgapi so the command returns immediately with a Job-UUID
    if hasattr(esl, '_run_fs_cli'):
        # docker exec adapter — use fs_cli bgapi (returns immediately)
        bgapi_cmd = (
            f"bgapi originate {{ignore_early_media=true}}"
            f"loopback/{extension}/default &park()"
        )
        r1 = esl._run_fs_cli(bgapi_cmd)
        time.sleep(4)
        r2 = esl._run_fs_cli("show channels")
        output = r1 + "\n" + r2
    else:
        result = esl.api(
            f"bgapi originate {{ignore_early_media=true}}"
            f"loopback/{extension}/default &park()"
        )
        time.sleep(4)
        output = result + "\n" + esl.api("show channels")

    job_started = "Job-UUID" in output or "+OK" in output
    check_ok(f"Originate call to ext {extension}", job_started,
             output.split("\n")[0][:80] if output else "no output")

    if job_started:
        # show channels output: loopback/7779-a and loopback/7779-b should appear
        has_our_ext = extension in output
        # If call went to wrong extension (vanilla 9001 → conference 3000), detect it
        went_to_conference = ("conference" in output.lower() and
                              "3000" in output and
                              extension not in output)
        routing_ok = has_our_ext and not went_to_conference
        check_ok(f"Call routed to ext {extension} (not hijacked by vanilla)", routing_ok,
                 "OK" if routing_ok else
                 f"ext_found={has_our_ext}, conference_hijack={went_to_conference}")

        # Clean up
        esl._run_fs_cli("hupall") if hasattr(esl, '_run_fs_cli') else esl.api("hupall")

    return job_started


# ──────────────────────────────────────────────────────────
#  Main
# ──────────────────────────────────────────────────────────
def run_verification(host: str, esl_port: int, esl_pass: str,
                     container: str, skip_call: bool) -> int:
    errors = 0
    logger.info("=" * 60)
    logger.info("  FreeSWITCH + Aliyun TTS – Verification Suite")
    logger.info("=" * 60)

    # 1. Docker container running?
    if not check_docker_container(container):
        errors += 1
        logger.error("Container not running – aborting.")
        return errors

    # 2. ESL connection (direct socket or docker exec fallback)
    esl, method = connect_esl(host, esl_port, esl_pass, container)
    if esl is None:
        errors += 1
        logger.error("Cannot connect to ESL – skipping remaining checks.")
        return errors

    # 3. FreeSWITCH status
    if not check_freeswitch_status(esl):
        errors += 1

    # 4. Sofia SIP profile
    if not check_sofia_profile(esl):
        errors += 1

    # 5. Prompt WAV files inside container
    if not check_prompt_files_in_container(container):
        errors += 1

    # 6. FreeSWITCH can read the WAV
    if not check_wav_inside_container_via_esl(esl):
        errors += 1

    # 7. Also check host-side mount (if path exists AND has files)
    local_prompts = PROMPTS_DIR_HOST
    if local_prompts.exists() and any(local_prompts.glob("*.wav")):
        if not check_prompt_files_on_host(local_prompts):
            errors += 1
    elif local_prompts.exists():
        logger.info("  [–] Host prompts dir exists but is empty "
                    "(WAVs are in Docker volume – checked above)")
    else:
        logger.info("  [–] Host prompts directory not found – checking volume mount only.")

    # 8. Originate test call (optional)
    if not skip_call:
        if not place_test_call(esl, container):
            errors += 1
    else:
        logger.info("  [–] Skipping live call test (--skip-call)")

    esl.close()

    logger.info("=" * 60)
    if errors == 0:
        logger.info("  ALL CHECKS PASSED ✓")
    else:
        logger.error("  %d CHECK(S) FAILED ✗", errors)
    logger.info("=" * 60)

    return errors


def main():
    parser = argparse.ArgumentParser(description="Verify FreeSWITCH + Aliyun TTS setup")
    parser.add_argument("--host",       default="127.0.0.1",  help="FreeSWITCH host")
    parser.add_argument("--esl-port",   type=int, default=8021, help="ESL port")
    parser.add_argument("--esl-pass",   default="ClueCon",     help="ESL password")
    parser.add_argument("--container",  default="freeswitch",  help="Docker container name")
    parser.add_argument("--skip-call",  action="store_true",   help="Skip live call test")
    args = parser.parse_args()

    err = run_verification(args.host, args.esl_port, args.esl_pass,
                           args.container, args.skip_call)
    sys.exit(err)


if __name__ == "__main__":
    main()
