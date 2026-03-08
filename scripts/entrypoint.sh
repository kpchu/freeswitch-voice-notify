#!/bin/bash
set -e

echo "=============================================="
echo " FreeSWITCH + Aliyun TTS  – Container Start"
echo "=============================================="

PROMPTS_DIR="/usr/share/freeswitch/sounds/custom/prompts"
MUSIC_DIR="/usr/share/freeswitch/sounds/custom/music"

# Create sound directories
mkdir -p "$PROMPTS_DIR" "$MUSIC_DIR"

# ── Generate prompt WAV files ─────────────────────────────
echo "[entrypoint] Generating Aliyun TTS prompt files..."

FALLBACK_FLAG=""
if [[ -z "$ALIYUN_ACCESS_KEY_ID" || -z "$ALIYUN_ACCESS_KEY_SECRET" || -z "$ALIYUN_APP_KEY" ]]; then
    echo "[entrypoint] WARNING: Aliyun credentials not set. Using fallback tone WAVs."
    FALLBACK_FLAG="--fallback"
fi

python3 /usr/local/bin/generate_prompts.py \
    --output-dir "$PROMPTS_DIR" \
    $FALLBACK_FLAG

echo "[entrypoint] Prompt generation complete. Files:"
ls -lh "$PROMPTS_DIR" 2>/dev/null || echo "  (none found)"

# ── Fix permissions ───────────────────────────────────────
for dir in /usr/share/freeswitch /var/log/freeswitch /var/lib/freeswitch; do
    if [ -d "$dir" ]; then
        # find user: freeswitch or daemon
        FS_USER="freeswitch"
        id "$FS_USER" > /dev/null 2>&1 || FS_USER="daemon"
        chown -R "$FS_USER:$FS_USER" "$dir" 2>/dev/null || true
    fi
done

# ── Start FreeSWITCH ──────────────────────────────────────
echo "[entrypoint] Starting FreeSWITCH..."

# Detect FreeSWITCH binary location
FS_BIN=$(which freeswitch 2>/dev/null || echo "/usr/bin/freeswitch")

# Detect config directory (from volume mount or default)
if [ -f "/etc/freeswitch/freeswitch.xml" ]; then
    FS_CONF="-conf /etc/freeswitch"
else
    FS_CONF=""
fi

# Detect user for freeswitch
FS_USER_FLAG=""
if id "freeswitch" > /dev/null 2>&1; then
    FS_USER_FLAG="-u freeswitch -g freeswitch"
fi

exec $FS_BIN \
    $FS_CONF \
    $FS_USER_FLAG \
    -log /var/log/freeswitch \
    -db /var/lib/freeswitch/db \
    -recordings /var/lib/freeswitch/recordings \
    -nf

