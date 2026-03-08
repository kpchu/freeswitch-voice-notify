#!/usr/bin/env python3
"""
Aliyun (Alibaba Cloud) TTS Integration for FreeSWITCH
Uses Aliyun NLS (Natural Language Service) REST API to generate WAV prompts.

Aliyun NLS TTS API Docs:
  https://help.aliyun.com/document_detail/84435.html

Standard audio format for telephony:
  - Sample rate: 8000 Hz
  - Channels: 1 (mono)
  - Bit depth: 16-bit PCM
  - Format: WAV
"""

import os
import sys
import json
import time
import hmac
import base64
import hashlib
import logging
import argparse
import urllib.parse
import urllib.request
import urllib.error
from pathlib import Path
from datetime import datetime, timezone

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler()],
)
logger = logging.getLogger(__name__)

# ──────────────────────────────────────────────────────────
#  Aliyun NLS TTS REST API client
# ──────────────────────────────────────────────────────────
class AliyunTTS:
    """
    Calls the Aliyun NLS REST synthesizer endpoint.

    Endpoint:
        POST https://nls-gateway.cn-shanghai.aliyuncs.com/stream/v1/tts
    Auth:
        Bearer token obtained from the token endpoint.
    """

    TOKEN_URL = "https://nls-gateway.cn-shanghai.aliyuncs.com/rest/v1/token"
    TTS_URL   = "https://nls-gateway.cn-shanghai.aliyuncs.com/stream/v1/tts"

    def __init__(
        self,
        access_key_id: str,
        access_key_secret: str,
        app_key: str,
        voice: str = "xiaoyun",
        sample_rate: int = 8000,
        speech_rate: int = 0,     # -500 .. +500
        pitch_rate: int = 0,      # -500 .. +500
        volume: int = 50,         # 0 .. 100
    ):
        self.access_key_id     = access_key_id
        self.access_key_secret = access_key_secret
        self.app_key           = app_key
        self.voice             = voice
        self.sample_rate       = sample_rate
        self.speech_rate       = speech_rate
        self.pitch_rate        = pitch_rate
        self.volume            = volume
        self._token            = None
        self._token_expiry     = 0

    # ------------------------------------------------------------------
    # Token management
    # ------------------------------------------------------------------
    def _get_token(self) -> str:
        """Fetch / refresh Aliyun NLS access token."""
        if self._token and time.time() < self._token_expiry - 60:
            return self._token

        params = {
            "AccessKeyId":        self.access_key_id,
            "Action":             "CreateToken",
            "Format":             "JSON",
            "RegionId":           "cn-shanghai",
            "SignatureMethod":    "HMAC-SHA1",
            "SignatureNonce":     self._nonce(),
            "SignatureVersion":   "1.0",
            "Timestamp":         datetime.now(timezone.utc).strftime(
                                     "%Y-%m-%dT%H:%M:%SZ"
                                 ),
            "Version":            "2019-02-28",
        }

        # Build sorted query string for signing
        sorted_params = sorted(params.items())
        encoded       = urllib.parse.urlencode(sorted_params)
        str_to_sign   = (
            "POST&"
            + urllib.parse.quote("/", safe="")
            + "&"
            + urllib.parse.quote(encoded, safe="")
        )

        key    = (self.access_key_secret + "&").encode("utf-8")
        hashed = hmac.new(key, str_to_sign.encode("utf-8"), hashlib.sha1)
        sig    = base64.b64encode(hashed.digest()).decode("utf-8")
        params["Signature"] = sig

        body = urllib.parse.urlencode(params).encode("utf-8")
        req  = urllib.request.Request(
            self.TOKEN_URL,
            data=body,
            method="POST",
        )
        req.add_header("Content-Type", "application/x-www-form-urlencoded")

        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read())

        self._token        = data["Token"]["Id"]
        self._token_expiry = data["Token"]["ExpireTime"]
        logger.info("Obtained Aliyun NLS token (expires %d)", self._token_expiry)
        return self._token

    @staticmethod
    def _nonce() -> str:
        import uuid
        return str(uuid.uuid4()).replace("-", "")

    # ------------------------------------------------------------------
    # TTS synthesis
    # ------------------------------------------------------------------
    def synthesize(self, text: str, output_path: str) -> bool:
        """
        Synthesize `text` to a WAV file at `output_path`.

        Returns True on success, False on failure.
        """
        try:
            token = self._get_token()
        except Exception as exc:
            logger.error("Failed to get token: %s", exc)
            return False

        payload = {
            "appkey":      self.app_key,
            "text":        text,
            "token":       token,
            "format":      "wav",
            "sample_rate": self.sample_rate,
            "voice":       self.voice,
            "volume":      self.volume,
            "speech_rate": self.speech_rate,
            "pitch_rate":  self.pitch_rate,
        }

        body = json.dumps(payload).encode("utf-8")
        req  = urllib.request.Request(
            self.TTS_URL,
            data=body,
            method="POST",
        )
        req.add_header("Content-Type", "application/json")

        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                content_type = resp.headers.get("Content-Type", "")
                if "audio/" in content_type or "application/octet-stream" in content_type:
                    audio_data = resp.read()
                    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
                    with open(output_path, "wb") as f:
                        f.write(audio_data)
                    logger.info("Saved TTS audio → %s (%d bytes)", output_path, len(audio_data))
                    return True
                else:
                    # Error response in JSON
                    error_body = resp.read().decode("utf-8")
                    logger.error("TTS API error: %s", error_body)
                    return False
        except urllib.error.HTTPError as exc:
            logger.error("HTTP %d from TTS API: %s", exc.code, exc.read().decode())
            return False
        except Exception as exc:
            logger.error("TTS synthesis failed: %s", exc)
            return False


# ──────────────────────────────────────────────────────────
#  Fallback: generate silent / tone WAV without API
# ──────────────────────────────────────────────────────────
def generate_fallback_wav(output_path: str, duration_secs: float = 1.0):
    """
    Write a minimal valid 8000 Hz mono 16-bit PCM WAV file filled with
    silence.  Used when Aliyun credentials are not configured.
    """
    import struct, math

    sample_rate  = 8000
    num_channels = 1
    bits         = 16
    num_samples  = int(sample_rate * duration_secs)

    # 440 Hz test tone, 0.3 amplitude
    samples = [
        int(0.3 * 32767 * math.sin(2 * math.pi * 440 * i / sample_rate))
        for i in range(num_samples)
    ]
    raw = struct.pack(f"<{num_samples}h", *samples)

    byte_rate    = sample_rate * num_channels * bits // 8
    block_align  = num_channels * bits // 8
    data_size    = len(raw)
    header       = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", 36 + data_size, b"WAVE",
        b"fmt ", 16,
        1, num_channels, sample_rate, byte_rate, block_align, bits,
        b"data", data_size,
    )

    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, "wb") as f:
        f.write(header + raw)
    logger.info("Generated fallback WAV → %s", output_path)


# ──────────────────────────────────────────────────────────
#  CLI entry-point
# ──────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(
        description="Generate FreeSWITCH prompt WAV files via Aliyun TTS"
    )
    parser.add_argument("--text",    required=True,  help="Text to synthesize")
    parser.add_argument("--output",  required=True,  help="Output WAV file path")
    parser.add_argument("--voice",   default="xiaoyun", help="Aliyun TTS voice")
    parser.add_argument("--rate",    type=int, default=8000, help="Sample rate (8000/16000)")
    parser.add_argument("--fallback", action="store_true",
                        help="Generate a fallback tone WAV (no API call)")
    args = parser.parse_args()

    if args.fallback:
        generate_fallback_wav(args.output)
        return 0

    access_key_id     = os.environ.get("ALIYUN_ACCESS_KEY_ID", "")
    access_key_secret = os.environ.get("ALIYUN_ACCESS_KEY_SECRET", "")
    app_key           = os.environ.get("ALIYUN_APP_KEY", "")

    if not all([access_key_id, access_key_secret, app_key]):
        logger.warning("Aliyun credentials not set – generating fallback WAV")
        generate_fallback_wav(args.output, duration_secs=2.0)
        return 0

    tts = AliyunTTS(
        access_key_id=access_key_id,
        access_key_secret=access_key_secret,
        app_key=app_key,
        voice=args.voice,
        sample_rate=args.rate,
    )
    success = tts.synthesize(args.text, args.output)
    return 0 if success else 1


if __name__ == "__main__":
    sys.exit(main())
