#!/usr/bin/env python3
"""
Generate all FreeSWITCH prompt WAV files using Aliyun TTS.

Prompts defined here follow the standard telephony audio format:
  - 8000 Hz, mono, 16-bit PCM WAV

Run:
    python3 generate_prompts.py [--fallback] [--output-dir /path/to/prompts]
"""

import os
import sys
import logging
import argparse
from pathlib import Path

# Make sure aliyun_tts module is importable
sys.path.insert(0, str(Path(__file__).parent))
from aliyun_tts import AliyunTTS, generate_fallback_wav

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger(__name__)

# ──────────────────────────────────────────────────────────
#  Prompt definitions
#  key  → output filename (without .wav)
#  text → Chinese text to synthesize (or English)
# ──────────────────────────────────────────────────────────
PROMPTS = {
    "welcome": (
        "您好，欢迎致电客户服务热线。"
        "Your call is important to us. Welcome to our service hotline."
    ),
    "main_menu": (
        "请选择您需要的服务：按 1 进入技术支持，按 2 联系销售团队，"
        "按 0 转接人工客服，按 9 重新播放本菜单。"
    ),
    "option1_support": (
        "您已选择技术支持。正在为您转接，请稍候。"
        "You have selected technical support. Please hold while we connect you."
    ),
    "option2_sales": (
        "您已选择销售团队。正在为您转接，请稍候。"
        "You have selected the sales team. Please hold while we connect you."
    ),
    "invalid_input": (
        "对不起，您的输入无效，请重新选择。"
        "Sorry, invalid input. Please try again."
    ),
    "goodbye": (
        "感谢您的来电，再见。"
        "Thank you for calling. Goodbye."
    ),
    "echo_test": (
        "您好，这是回声测试。请在提示音后讲话，系统将重复您的声音。"
    ),
    "not_found": (
        "对不起，您拨打的号码不存在或暂时无法接通，请核实后再拨。"
    ),
    "hold_music_announce": (
        "请稍候，您的通话正在排队中，感谢您的耐心等待。"
    ),
}


def generate_all(output_dir: str, fallback: bool = False):
    """Generate all prompts into output_dir."""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)

    if fallback:
        logger.info("Using fallback WAV generator (no Aliyun API call)")
        for name, text in PROMPTS.items():
            dst = str(out / f"{name}.wav")
            generate_fallback_wav(dst, duration_secs=2.0)
            logger.info("  ✓ %s", dst)
        return

    # Real Aliyun TTS path
    access_key_id     = os.environ.get("ALIYUN_ACCESS_KEY_ID", "")
    access_key_secret = os.environ.get("ALIYUN_ACCESS_KEY_SECRET", "")
    app_key           = os.environ.get("ALIYUN_APP_KEY", "")

    if not all([access_key_id, access_key_secret, app_key]):
        logger.warning(
            "Aliyun credentials not found in environment. "
            "Falling back to synthetic WAV files.\n"
            "Set ALIYUN_ACCESS_KEY_ID, ALIYUN_ACCESS_KEY_SECRET, ALIYUN_APP_KEY "
            "to generate real TTS audio."
        )
        for name, text in PROMPTS.items():
            dst = str(out / f"{name}.wav")
            generate_fallback_wav(dst, duration_secs=2.0)
        return

    tts = AliyunTTS(
        access_key_id=access_key_id,
        access_key_secret=access_key_secret,
        app_key=app_key,
        voice=os.environ.get("ALIYUN_TTS_VOICE", "xiaoyun"),
        sample_rate=int(os.environ.get("ALIYUN_TTS_SAMPLE_RATE", "8000")),
        volume=80,
        speech_rate=0,
    )

    failed = []
    for name, text in PROMPTS.items():
        dst = str(out / f"{name}.wav")
        logger.info("Synthesizing '%s' …", name)
        ok = tts.synthesize(text, dst)
        if ok:
            logger.info("  ✓ %s", dst)
        else:
            logger.error("  ✗ Failed to generate %s, using fallback", name)
            generate_fallback_wav(dst, duration_secs=2.0)
            failed.append(name)

    if failed:
        logger.warning("Fallback used for: %s", failed)
    else:
        logger.info("All %d prompts generated successfully via Aliyun TTS.", len(PROMPTS))


def main():
    parser = argparse.ArgumentParser(description="Generate FreeSWITCH prompts via Aliyun TTS")
    parser.add_argument(
        "--output-dir",
        default="/usr/share/freeswitch/sounds/custom/prompts",
        help="Directory to write WAV files",
    )
    parser.add_argument(
        "--fallback",
        action="store_true",
        help="Generate synthetic tone WAVs without calling Aliyun API",
    )
    args = parser.parse_args()

    generate_all(args.output_dir, fallback=args.fallback)
    return 0


if __name__ == "__main__":
    sys.exit(main())
