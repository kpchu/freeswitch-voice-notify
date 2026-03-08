#!/usr/bin/env python3
"""
FreeSWITCH Voice Notification HTTP API
=======================================
Exposes a simple REST API to trigger voice notifications via FreeSWITCH.

Endpoints:
  POST /notify              - Trigger notification call (plays static WAV)
  POST /tts-notify          - Trigger TTS notification call (converts text → WAV)
  GET  /notify/<callId>     - Check call status (from FS event log)
  GET  /registrations       - List currently registered softphones
  GET  /health              - Service health check

Usage:
  curl -X POST http://localhost:8080/tts-notify \\
       -H 'Content-Type: application/json' \\
       -d '{"extension": "1000", "text": "Hello, this is a test message."}'

  Response:
    {"callId": "abc123", "status": "dispatched", "extension": "1000", ...}
"""

import os
import re
import socket
import subprocess
import time
import uuid
import logging
from datetime import datetime, timezone
from pathlib import Path
from flask import Flask, request, jsonify

# ─── Config (override via environment variables) ──────────────────────────────
FS_HOST              = os.environ.get("FS_HOST",              "freeswitch")
FS_ESL_PORT          = int(os.environ.get("FS_ESL_PORT",      "8021"))
FS_ESL_PASS          = os.environ.get("FS_ESL_PASS",          "ClueCon")
FS_DIALPLAN_EXT      = os.environ.get("FS_DIALPLAN_EXT",      "7785")
FS_TTS_DIALPLAN_EXT  = os.environ.get("FS_TTS_DIALPLAN_EXT", "7787")
FS_DEFAULT_EXT       = os.environ.get("FS_DEFAULT_EXT",       "1000")
API_PORT             = int(os.environ.get("API_PORT",         "8080"))
# Directory where the api container writes TTS WAVs (must also be mounted in FS)
TTS_AUDIO_DIR        = os.environ.get("TTS_AUDIO_DIR",        "/tts-audio")
# The *same* volume as seen from inside the FreeSWITCH container
TTS_FS_AUDIO_DIR     = os.environ.get("TTS_FS_AUDIO_DIR",     "/usr/share/freeswitch/sounds/custom/tts")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger(__name__)

app = Flask(__name__)

# ─── Chinese language helpers ─────────────────────────────────────────────────

# Matches any CJK Unified Ideograph (covers both simplified and traditional)
_CJK_RE = re.compile(
    r'[\u4e00-\u9fff'        # CJK Unified Ideographs
    r'\u3400-\u4dbf'         # CJK Extension A
    r'\uf900-\ufaff'         # CJK Compatibility Ideographs
    r'\u2e80-\u2eff'         # CJK Radicals Supplement
    r']'
)

# Heuristic set of high-frequency Traditional-only characters not used in Simplified
_TRADITIONAL_MARKERS = frozenset(
    '繁體傳統說話語標來親點個時無國會這從對開實現關學們'
    '歡謝請電號應該與後發現給還長'
)


def _detect_language(text: str) -> str:
    """
    Return 'zh' if text is primarily Chinese (either script), 'en' otherwise.
    A text is considered Chinese when ≥15 % of its non-space characters are CJK.
    """
    stripped = text.replace(' ', '')
    if not stripped:
        return 'en'
    cjk_count = len(_CJK_RE.findall(stripped))
    return 'zh' if cjk_count / len(stripped) >= 0.15 else 'en'


def _is_traditional(text: str) -> bool:
    """Heuristic: return True when text likely uses Traditional Chinese."""
    return bool(_TRADITIONAL_MARKERS & set(text))


def _normalize_chinese(text: str, variant: str = "zh") -> str:
    """
    Convert CJK text to Simplified Chinese so espeak-ng gives the most
    accurate Mandarin pronunciation.

    Variant-to-config mapping:
      zh / zh-cn  →  t2s   (Traditional → Simplified, generic)
      zh-tw       →  tw2s  (Taiwan Traditional → Simplified)
      zh-hk       →  hk2s  (Hong Kong Traditional → Simplified)

    Falls back to the original text if opencc is unavailable.
    """
    _VARIANT_CONFIG = {
        "zh-tw": "tw2s",
        "zh-hk": "hk2s",
    }
    config = _VARIANT_CONFIG.get(variant.lower(), "t2s")
    try:
        import opencc  # opencc-python-reimplemented (pure Python)
        converter = opencc.OpenCC(config)
        return converter.convert(text)
    except Exception as exc:
        log.warning("opencc unavailable (config=%s), skipping conversion: %s", config, exc)
        return text


# ─── Minimal ESL client (no external library required) ───────────────────────

class ESLClient:
    """Pure-socket FreeSWITCH Event Socket client."""

    def __init__(self, host: str, port: int, password: str, timeout: int = 5):
        self.host     = host
        self.port     = port
        self.password = password
        self.timeout  = timeout
        self._sock    = None

    def connect(self) -> bool:
        try:
            self._sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
            banner = self._recv()
            if b"auth/request" not in banner:
                log.error("ESL: unexpected banner: %s", banner[:100])
                return False
            self._send(f"auth {self.password}\n\n")
            resp = self._recv()
            ok = b"Reply-Text: +OK" in resp
            if not ok:
                log.error("ESL: auth failed: %s", resp[:200])
            return ok
        except Exception as exc:
            log.error("ESL connect %s:%d failed: %s", self.host, self.port, exc)
            return False

    def api(self, cmd: str, timeout: int = 10) -> str:
        """Send an API command and return the response body."""
        self._send(f"api {cmd}\n\n")
        resp = self._recv(timeout=timeout)
        # Response format: headers\n\nbody
        parts = resp.decode(errors="replace").split("\n\n", 1)
        return parts[-1].strip() if parts else ""

    def bgapi(self, cmd: str) -> str:
        """Send a bgapi command, return the Job-UUID."""
        self._send(f"bgapi {cmd}\n\n")
        resp = self._recv(timeout=10)
        decoded = resp.decode(errors="replace")
        for line in decoded.splitlines():
            if line.startswith("Job-UUID:"):
                return line.split(":", 1)[1].strip()
        return ""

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
                if b"\n\n" in buf:
                    break
        except socket.timeout:
            pass
        return buf

    def close(self):
        if self._sock:
            try:
                self._sock.close()
            except Exception:
                pass
            self._sock = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def get_esl() -> ESLClient:
    """Create and authenticate a new ESL connection. Raises on failure."""
    client = ESLClient(FS_HOST, FS_ESL_PORT, FS_ESL_PASS)
    if not client.connect():
        raise ConnectionError(
            f"Cannot connect to FreeSWITCH ESL at {FS_HOST}:{FS_ESL_PORT}"
        )
    return client


# ─── Routes ──────────────────────────────────────────────────────────────────

@app.route("/health", methods=["GET"])
def health():
    """Health check — also verifies ESL connectivity."""
    try:
        with get_esl() as esl:
            status = esl.api("status")
        fs_ready = "is ready" in status
        return jsonify({
            "api":       "ok",
            "freeswitch": "ready" if fs_ready else "not ready",
            "esl":       f"{FS_HOST}:{FS_ESL_PORT}",
            "timestamp": _now(),
        }), 200 if fs_ready else 503
    except ConnectionError as exc:
        return jsonify({
            "api":       "ok",
            "freeswitch": "unreachable",
            "error":     str(exc),
            "timestamp": _now(),
        }), 503


@app.route("/registrations", methods=["GET"])
def registrations():
    """List currently registered softphone extensions."""
    try:
        with get_esl() as esl:
            raw = esl.api("show registrations")
        entries = _parse_registrations(raw)
        return jsonify({
            "count":       len(entries),
            "registrations": entries,
            "timestamp":   _now(),
        })
    except ConnectionError as exc:
        return jsonify({"error": str(exc)}), 503


# ─── TTS helper ──────────────────────────────────────────────────────────────

# Supported language codes and the corresponding espeak-ng voice names
_ESPEAK_VOICES: dict[str, str] = {
    "en":    "en-us",   # English (US)
    "zh":    "zh",      # Mandarin Chinese (Simplified or Traditional)
    "zh-cn": "zh",      # Mandarin – Simplified Chinese
    "zh-tw": "zh",      # Mandarin – Traditional Chinese (Taiwan)
    "zh-hk": "zh-yue",  # Cantonese – Traditional Chinese (Hong Kong)
    "yue":   "zh-yue",  # Cantonese alias
}

# Words per minute for each language (Chinese sounds natural slower)
_ESPEAK_SPEED: dict[str, str] = {
    "en":    "140",
    "zh":    "120",
    "zh-cn": "120",
    "zh-tw": "120",
    "zh-hk": "110",
    "yue":   "110",
}


def _tts_generate(text: str, filename: str, language: str = "en") -> str:
    """
    Convert *text* to a telephony-grade WAV file using espeak-ng + sox.

    Args:
        text:     Text to synthesise.
        filename: Output filename (placed in TTS_AUDIO_DIR).
        language: BCP-47-style code: 'en', 'zh', 'zh-cn', 'zh-tw', 'zh-hk'.
                  Defaults to 'en'.  Chinese variants all use espeak-ng's 'zh'
                  voice (Mandarin); 'zh-hk' / 'yue' uses the Cantonese voice.

    Returns:
        Full path to the generated WAV file inside the api container.

    Pipeline:
      espeak-ng  →  22050 Hz PCM WAV  →  sox resample  →  8 kHz / 16-bit / mono WAV
    """
    lang_key = language.lower()
    voice    = _ESPEAK_VOICES.get(lang_key, "en-us")
    speed    = _ESPEAK_SPEED.get(lang_key, "140")

    # Traditional → Simplified conversion improves Mandarin TTS accuracy
    if lang_key in ("zh", "zh-cn", "zh-tw", "zh-hk") and _is_traditional(text):
        log.info("TTS: Traditional Chinese detected — converting to Simplified (variant=%s)", lang_key)
        text = _normalize_chinese(text, variant=lang_key)
    elif lang_key in ("zh", "zh-cn"):
        # Simplified already; normalise anyway to handle any mixed-script edge cases
        text = _normalize_chinese(text, variant=lang_key)

    audio_dir = Path(TTS_AUDIO_DIR)
    audio_dir.mkdir(parents=True, exist_ok=True)

    raw_path   = audio_dir / f"_raw_{filename}"
    final_path = audio_dir / filename

    log.info("TTS: lang=%s voice=%s speed=%s text=%r", lang_key, voice, speed, text[:80])

    # Step 1: espeak-ng → raw WAV (22050 Hz by default)
    cmd_espeak = [
        "espeak-ng",
        "-v", voice,
        "-s", speed,
        "-a", "200",      # amplitude (0-200)
        "-w", str(raw_path),
        text,
    ]
    result = subprocess.run(cmd_espeak, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"espeak-ng failed (voice={voice}): {result.stderr}")

    # Step 2: sox → 8000 Hz / 16-bit / mono (telephony standard)
    cmd_sox = [
        "sox",
        str(raw_path),
        "-r", "8000",
        "-c", "1",
        "-b", "16",
        "-e", "signed-integer",
        str(final_path),
    ]
    result = subprocess.run(cmd_sox, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"sox conversion failed: {result.stderr}")

    # Clean up the intermediate raw file
    raw_path.unlink(missing_ok=True)

    log.info("TTS WAV generated: %s (%s)", final_path, language)
    return str(final_path)


@app.route("/tts-notify", methods=["POST"])
def tts_notify():
    """
    Generate a TTS audio file from *text* and trigger a voice notification call.

    Request body (JSON):
      {
        "extension": "1000",              // target extension (default: 1000)
        "text":      "Your message here"  // text to convert to speech (required)
      }

    Response 202:
      {
        "callId":    "uuid",
        "status":    "dispatched",
        "extension": "1000",
        "dialplan":  "7787",
        "text":      "Your message here",
        "audioFile": "tts-<uuid>.wav",
        "timestamp": "2026-03-07T..."
      }
    """
    body      = request.get_json(silent=True) or {}
    extension = str(body.get("extension", FS_DEFAULT_EXT))
    text      = body.get("text", "").strip()
    # language: 'auto' (default), 'en', 'zh', 'zh-cn', 'zh-tw', 'zh-hk'
    lang_param = body.get("language", "auto").strip().lower()

    if not extension.isdigit():
        return jsonify({"error": "extension must be numeric"}), 400
    if not text:
        return jsonify({"error": "text field is required and must not be empty"}), 400
    if len(text) > 500:
        return jsonify({"error": "text must be 500 characters or fewer"}), 400
    if lang_param not in ("auto", "en", "zh", "zh-cn", "zh-tw", "zh-hk", "yue"):
        return jsonify({"error": "language must be one of: auto, en, zh, zh-cn, zh-tw, zh-hk, yue"}), 400

    # Auto-detect language when caller didn't specify
    if lang_param == "auto":
        language = _detect_language(text)
        log.info("TTS-Notify: auto-detected language=%s for text=%r", language, text[:60])
    else:
        language = lang_param

    log.info("TTS-Notify request: extension=%s lang=%s text=%r", extension, language, text)

    # Generate a unique filename for this request
    call_uuid = str(uuid.uuid4())
    wav_filename = f"tts-{call_uuid}.wav"

    # Generate TTS WAV
    try:
        _tts_generate(text, wav_filename, language=language)
    except Exception as exc:
        log.error("TTS generation failed: %s", exc)
        return jsonify({"error": f"TTS generation failed: {exc}"}), 500

    # Path as seen inside the FreeSWITCH container (via shared volume)
    fs_wav_path = f"{TTS_FS_AUDIO_DIR}/{wav_filename}"

    try:
        with get_esl() as esl:
            # Confirm extension is registered
            regs = esl.api("show registrations")
            registered_exts = [r["reg_user"] for r in _parse_registrations(regs)]
            if extension not in registered_exts:
                return jsonify({
                    "error":      "extension not registered",
                    "extension":  extension,
                    "registered": registered_exts,
                    "hint":       "Open Zoiper and check the account status",
                    "timestamp":  _now(),
                }), 404

            # Originate call with tts_file channel variable
            # {tts_file=...} passes a channel variable to the dialplan
            cmd = (
                f"originate {{tts_file={fs_wav_path}}}"
                f"user/{extension} {FS_TTS_DIALPLAN_EXT} XML default"
            )
            job_uuid = esl.bgapi(cmd)

    except ConnectionError as exc:
        return jsonify({"error": str(exc)}), 503

    if not job_uuid:
        return jsonify({"error": "originate failed — no Job-UUID returned"}), 500

    log.info("TTS dispatched: ext=%s lang=%s job_uuid=%s wav=%s", extension, language, job_uuid, wav_filename)
    return jsonify({
        "callId":    job_uuid,
        "status":    "dispatched",
        "extension": extension,
        "dialplan":  FS_TTS_DIALPLAN_EXT,
        "language":  language,
        "text":      text,
        "audioFile": wav_filename,
        "timestamp": _now(),
    }), 202


@app.route("/notify", methods=["POST"])
def notify():
    """
    Trigger a voice notification call.

    Request body (JSON, all fields optional):
      {
        "extension": "1000",    // target extension (default: 1000)
        "message":   "hello"    // reserved for future TTS (ignored today)
      }

    Response:
      {
        "callId":    "uuid",        // Job-UUID assigned by FreeSWITCH
        "status":    "dispatched",
        "extension": "1000",
        "dialplan":  "7785",
        "timestamp": "2026-03-07T..."
      }
    """
    body      = request.get_json(silent=True) or {}
    extension = str(body.get("extension", FS_DEFAULT_EXT))

    if not extension.isdigit():
        return jsonify({"error": "extension must be numeric"}), 400

    log.info("Notify request: extension=%s", extension)

    try:
        with get_esl() as esl:
            # Confirm extension is registered before dispatching
            regs = esl.api("show registrations")
            registered_exts = [r["reg_user"] for r in _parse_registrations(regs)]
            if extension not in registered_exts:
                return jsonify({
                    "error":            "extension not registered",
                    "extension":        extension,
                    "registered":       registered_exts,
                    "hint":             "Open Zoiper and check the account status",
                    "timestamp":        _now(),
                }), 404

            # Dispatch the call
            cmd     = f"originate user/{extension} {FS_DIALPLAN_EXT} XML default"
            job_uuid = esl.bgapi(cmd)

        if not job_uuid:
            return jsonify({"error": "originate failed — no Job-UUID returned"}), 500

        log.info("Dispatched: ext=%s job_uuid=%s", extension, job_uuid)
        return jsonify({
            "callId":    job_uuid,
            "status":    "dispatched",
            "extension": extension,
            "dialplan":  FS_DIALPLAN_EXT,
            "timestamp": _now(),
        }), 202

    except ConnectionError as exc:
        return jsonify({"error": str(exc)}), 503


@app.route("/notify/<call_id>", methods=["GET"])
def notify_status(call_id: str):
    """
    Check status of a dispatched notification by Job-UUID.
    Queries the active channel list for the call.
    """
    try:
        with get_esl() as esl:
            # Check active channels
            channels = esl.api("show channels")
            active   = call_id in channels
        return jsonify({
            "callId":  call_id,
            "active":  active,
            "status":  "active" if active else "completed_or_not_found",
            "timestamp": _now(),
        })
    except ConnectionError as exc:
        return jsonify({"error": str(exc)}), 503


# ─── Helpers ─────────────────────────────────────────────────────────────────

def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_registrations(raw: str) -> list[dict]:
    """Parse 'show registrations' CSV output into a list of dicts."""
    lines = [l.strip() for l in raw.strip().splitlines() if l.strip()]
    if len(lines) < 2:
        return []
    headers = [h.strip() for h in lines[0].split(",")]
    results = []
    for line in lines[1:]:
        if line[0].isdigit() or line[0].isalpha():
            parts = line.split(",")
            if len(parts) >= len(headers):
                results.append(dict(zip(headers, parts)))
    return results


# ─── Entry point ─────────────────────────────────────────────────────────────

if __name__ == "__main__":
    log.info("Starting FreeSWITCH Notification API on port %d", API_PORT)
    log.info("FreeSWITCH ESL: %s:%d", FS_HOST, FS_ESL_PORT)
    app.run(host="0.0.0.0", port=API_PORT)
