# FreeSWITCH Voice Notification Setup

FreeSWITCH sends a SIP INVITE to a registered softphone. When the user answers, FreeSWITCH plays an audio file (static WAV **or** real-time TTS), then hangs up automatically.

---

## Quick Start

> Prerequisites: Docker running, Zoiper5 registered (see [Zoiper5 Setup](#one-time-zoiper5-setup) below).

```bash
# Static WAV notification (pre-recorded audio):
./scripts/notify.sh
make notify

# TTS notification — any text you want spoken:
make api-tts-notify TEXT="I am Oliver, good morning"
curl -X POST http://localhost:8080/tts-notify \
     -H 'Content-Type: application/json' \
     -d '{"extension": "1000", "text": "I am Oliver, good morning"}'

# Chinese TTS — language auto-detected from text:
curl -X POST http://localhost:8080/tts-notify \
     -H 'Content-Type: application/json' \
     -d '{"extension": "1000", "text": "你好，我是奥利弗，早安！"}'

# Traditional Chinese — auto-converted to Simplified before synthesis:
curl -X POST http://localhost:8080/tts-notify \
     -H 'Content-Type: application/json' \
     -d '{"extension": "1000", "text": "繁體中文，歡迎使用語音通知系統。"}'

# Explicit language override (zh / zh-cn / zh-tw / zh-hk / yue / en):
curl -X POST http://localhost:8080/tts-notify \
     -H 'Content-Type: application/json' \
     -d '{"extension": "1000", "text": "廣東話測試，早晨！", "language": "zh-hk"}'
```

Answer the call on Zoiper — FreeSWITCH hangs up automatically when done.

> **Audio starts 3 seconds after answering** — this post-answer pause ensures RTP is stable before playback begins.

---

## Architecture

```
                   ┌─────────────────────────────────────────┐
                   │         macOS host (Docker Desktop)      │
                   │                                         │
  Zoiper5 ◄──────► │  :5060 UDP/TCP  (SIP signalling)        │
  (softphone)      │  :16384-16484 UDP  (RTP audio)          │
                   │  :8080 TCP  (HTTP Notification API)     │
                   └────────────┬────────────────────────────┘
                                │  Docker bridge  172.20.0.x
                   ┌────────────▼────────────────────────────┐
                   │  freeswitch container                   │
                   │  sofia profile  :5060                   │
                   │  ext-rtp-ip     192.168.0.78 (Mac LAN)  │
                   │  ESL            :8021  (internal only)  │
                   │  dialplan 7785 → notification.wav       │
                   │  dialplan 7787 → ${tts_file} (dynamic)  │
                   └────────────▲────────────────────────────┘
                                │  ESL TCP 8021
                   ┌────────────┴────────────────────────────┐
                   │  fs-api container  (Flask)              │
                   │  POST /notify     → bgapi originate     │
                   │  POST /tts-notify → espeak-ng+sox → WAV │
                   │                     → bgapi originate   │
                   │  GET  /health, /registrations           │
                   └────────────┬────────────────────────────┘
                                │  shared Docker volume (tts-audio)
                   ┌────────────▼────────────────────────────┐
                   │  tts-audio volume                       │
                   │  api:        /tts-audio/                │
                   │  freeswitch: /usr/share/freeswitch/     │
                   │              sounds/custom/tts/         │
                   └─────────────────────────────────────────┘
```

---

## What Was Built

### 1. Docker Networking (bridge + port mapping)
`docker-compose.yml` uses **bridge** networking with explicit port mappings so macOS apps like Zoiper can reach the container:

| Port | Protocol | Purpose |
|------|----------|---------|
| 5060 | UDP + TCP | SIP signalling |
| 16384–16484 | UDP | RTP audio |

### 2. SIP Profile (`conf/sip_profiles/internal.xml`)
`ext-rtp-ip` and `ext-sip-ip` are set to the **Mac's LAN IP** (`192.168.0.78`).

> **If your LAN IP changes**, update these two lines and restart the container:
> ```xml
> <param name="ext-rtp-ip" value="192.168.0.78"/>
> <param name="ext-sip-ip" value="192.168.0.78"/>
> ```

### 3. RTP Port Range (`conf/autoload_configs/switch.conf.xml`)
Narrowed to 101 ports to keep Docker port mapping manageable:
```xml
<param name="rtp-start-port" value="16384"/>
<param name="rtp-end-port"   value="16484"/>
```

### 4. Notification Dialplan

**`conf/dialplan/default/04_notification_test.xml`**

| Extension | Name | Purpose |
|-----------|------|---------|
| `7785` | `voice-notification` | Plays `notification.wav` (static), then hangs up |
| `7786` | `notification-auto-answer-sim` | Loopback self-test — auto-answers and holds for 3 s |

**`conf/dialplan/default/05_tts_notification.xml`**

| Extension | Name | Purpose |
|-----------|------|---------|
| `7787` | `tts-voice-notification` | Plays `${tts_file}` channel variable path, then hangs up |

> **Wait before playback:** Extension 7787 (TTS) pauses **3 seconds** after the call is answered before starting audio, ensuring RTP is fully established. Extension 7785 (static WAV) uses a 500 ms pause.

### 5. Notification Audio (`sounds/music/notification.wav`)
- Content: *"Hello. I am OK. This is a test notification from FreeSWITCH."*
- Voice: macOS Samantha TTS (pre-recorded)
- Format: PCM 8 kHz / 16-bit / mono (telephony standard)
- Mounted into container at: `/usr/share/freeswitch/sounds/custom/music/notification.wav`

### 6. TTS Engine (espeak-ng + sox + opencc, built into `fs-api`)
`scripts/Dockerfile.api` installs `espeak-ng`, `sox`, and the pure-Python `opencc` library so the API container converts text to speech on-the-fly:

```
POST /tts-notify  →  language auto-detection (CJK ≥ 15 % → zh)
                  →  opencc T→S conversion  (Traditional → Simplified)
                  →  espeak-ng (text → 22 kHz WAV, voice selected by language)
                  →  sox (resample → 8 kHz / 16-bit / mono)
                  →  /tts-audio/tts-<uuid>.wav
                  →  bgapi originate {tts_file=<path>}user/1000 7787
```

**Supported languages / voices:**

| `language` value | espeak-ng voice | Script handled | opencc conversion |
|-----------------|-----------------|---------------|-------------------|
| `auto` (default) | detected from text | any | if Traditional detected |
| `en` | `en-us` | Latin | — |
| `zh` / `zh-cn` | `zh` (Mandarin) | Simplified Chinese | t2s (any Traditional → Simplified) |
| `zh-tw` | `zh` (Mandarin) | Traditional Chinese (Taiwan) | tw2s |
| `zh-hk` / `yue` | `zh-yue` (Cantonese) | Traditional Chinese (HK) | hk2s |

Generated WAV files are stored on the `tts-audio` shared Docker volume, visible to both:
- API container: `/tts-audio/`
- FreeSWITCH container: `/usr/share/freeswitch/sounds/custom/tts/`

### 7. HTTP Notification API (`scripts/api_server.py`)
Flask sidecar container (`fs-api`) on port **8080**.  
Connects to FreeSWITCH via ESL (`freeswitch:8021`) on the internal Docker bridge — never exposed to the outside.

| Method | Path | Description |
|--------|------|--------------|
| `GET`  | `/health` | API + FreeSWITCH status |
| `GET`  | `/registrations` | List registered softphones |
| `POST` | `/notify` | Trigger static WAV notification (ext 7785) |
| `POST` | `/tts-notify` | **Trigger TTS notification** — text → speech → call (ext 7787) |
| `GET`  | `/notify/<callId>` | Check if a call is still active |

### 8. ESL ACL (`conf/autoload_configs/acl.conf.xml` + `event_socket.conf.xml`)
Added an `esl-docker` ACL (default=allow) so the `fs-api` bridge container can reach ESL port 8021.

```xml
<!-- acl.conf.xml -->
<list name="esl-docker" default="allow">
</list>

<!-- event_socket.conf.xml -->
<param name="apply-inbound-acl" value="esl-docker"/>
```

---

## One-Time Zoiper5 Setup

1. Open Zoiper5 → **Create account** → **SIP Account**
2. Fill in:
   | Field | Value |
   |-------|-------|
   | Username | `1000` |
   | Password | `fslocal2026` |
   | Hostname | `192.168.0.78` *(your Mac LAN IP)* |
3. On the "testing configurations" screen, **SIP UDP** should show as found
4. Complete setup — the status icon should turn green (registered)

> The SIP server runs on the default port 5060, so no port suffix is needed in Zoiper.

---

## How to Run the Notification Test

### Prerequisites
```bash
# Start FreeSWITCH (if not already running)
docker compose up -d
```

### TTS notification (recommended — say anything)
```bash
make api-tts-notify TEXT="I am Oliver, good morning"
# or:
curl -X POST http://localhost:8080/tts-notify \
     -H 'Content-Type: application/json' \
     -d '{"extension": "1000", "text": "I am Oliver, good morning"}'
```

### Static WAV notification
```bash
./scripts/notify.sh          # calls extension 1000
./scripts/notify.sh 2000     # calls a different extension
make notify
```

### Manual one-liner (static WAV)
```bash
docker exec freeswitch fs_cli -x "bgapi originate user/1000 7785 XML default"
```

### Verify in logs
```bash
# Static WAV (7785)
docker logs freeswitch 2>&1 | grep -E "7785|PLAYBACK|notification" | tail -10

# TTS (7787)
docker logs freeswitch 2>&1 | grep -E "7787|PLAYBACK|tts-" | tail -10
```

Expected log sequence (both static and TTS):
```
[INFO]  === [7787] TTS Notification: call answered ===
[INFO]  === [7787] TTS Notification: PLAYBACK_START file=.../tts-<uuid>.wav ===
[DEBUG] done playing file tts-<uuid>.wav
[INFO]  === [7787] TTS Notification: PLAYBACK_STOP - hanging up ===
[NOTICE] Hangup [NORMAL_CLEARING]
```

---

## Loopback Self-Test (no softphone required)

```bash
# Static WAV loopback:
docker exec freeswitch fs_cli -x "bgapi originate loopback/7786 7785 XML default"

# TTS loopback (supply any pre-generated WAV):
docker exec freeswitch fs_cli -x \
  "bgapi originate {tts_file=/usr/share/freeswitch/sounds/custom/tts/test_output.wav}loopback/7786/default 7787 XML default"

make notify-loopback
```

The auto-answer simulator (7786) immediately answers and holds for **3 seconds** — enough to confirm the call flow for short clips. For full-length TTS audio, answer the call on **Zoiper** instead.

---

## HTTP API

A Flask sidecar container (`fs-api`) exposes a REST API on port **8080**. It connects to FreeSWITCH internally via ESL (port 8021) — no direct FreeSWITCH port exposure needed.

### Start the API
```bash
docker compose up -d api
# or build first if it's the first time:
docker compose build api && docker compose up -d api
```

### Endpoints

| Method | Path | Description |
|--------|------|--------------|
| `GET`  | `/health` | API + FreeSWITCH status |
| `GET`  | `/registrations` | List registered softphones |
| `POST` | `/notify` | Trigger static WAV notification (ext 7785) |
| `POST` | `/tts-notify` | **Trigger TTS notification** — text → speech → call (ext 7787) |
| `GET`  | `/notify/<callId>` | Check if a call is still active |

### POST /tts-notify — trigger a TTS notification call

```bash
# Via Make:
make api-tts-notify TEXT="I am Oliver, good morning"
make api-tts-notify EXT=2000 TEXT="Meeting in 5 minutes"

# Via test script:
./scripts/test_api.sh tts-notify
./scripts/test_api.sh tts-notify 1000 "Hello from TTS"

# Raw curl — English:
curl -X POST http://localhost:8080/tts-notify \
     -H 'Content-Type: application/json' \
     -d '{"extension": "1000", "text": "I am Oliver, good morning"}'

# Simplified Chinese (auto-detected):
curl -X POST http://localhost:8080/tts-notify \
     -H 'Content-Type: application/json' \
     -d '{"extension": "1000", "text": "你好，我是奥利弗，早安！今天天气很好。"}'

# Traditional Chinese (auto-detected, auto-converted to Simplified before synthesis):
curl -X POST http://localhost:8080/tts-notify \
     -H 'Content-Type: application/json' \
     -d '{"extension": "1000", "text": "繁體中文，歡迎使用語音通知系統。"}'

# Explicit Traditional Chinese — Taiwan Mandarin:
curl -X POST http://localhost:8080/tts-notify \
     -H 'Content-Type: application/json' \
     -d '{"extension": "1000", "text": "您好，這是一則語音通知。", "language": "zh-tw"}'

# Explicit Cantonese — Hong Kong:
curl -X POST http://localhost:8080/tts-notify \
     -H 'Content-Type: application/json' \
     -d '{"extension": "1000", "text": "你好，歡迎使用語音通知。", "language": "zh-hk"}'
```

Request body fields:

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `extension` | string | No | Target extension (default: `1000`) |
| `text` | string | **Yes** | Text to convert to speech (max 500 chars) |
| `language` | string | No | `auto` (default), `en`, `zh`, `zh-cn`, `zh-tw`, `zh-hk`, `yue` |

When `language` is `auto`, the API detects Chinese automatically if ≥ 15 % of the non-space characters are CJK.  Traditional Chinese characters are converted to Simplified before synthesis for more accurate Mandarin/Cantonese pronunciation.

Response `202 Accepted`:
```json
{
  "callId":    "a929efac-b0e2-4735-aaab-8417482d7fc4",
  "status":    "dispatched",
  "extension": "1000",
  "dialplan":  "7787",
  "language":  "zh",
  "text":      "你好，我是奥利弗，早安！",
  "audioFile": "tts-a929efac-....wav",
  "timestamp": "2026-03-07T10:00:00Z"
}
```

Answer the call on Zoiper — you'll hear the TTS voice. Audio starts **3 seconds** after answering.

### POST /notify — trigger a static WAV notification call

```bash
./scripts/test_api.sh notify          # extension 1000
./scripts/test_api.sh notify 2000     # extension 2000

curl -X POST http://localhost:8080/notify \
     -H 'Content-Type: application/json' \
     -d '{"extension": "1000"}'
```

Response `202 Accepted`:
```json
{
  "callId":    "cfc4666d-128a-453c-aa88-e7b0c649625f",
  "status":    "dispatched",
  "extension": "1000",
  "dialplan":  "7785",
  "timestamp": "2026-03-07T10:00:00Z"
}
```

### GET /health

```bash
./scripts/test_api.sh health
# or: curl http://localhost:8080/health
```
```json
{
  "api":        "ok",
  "freeswitch": "ready",
  "esl":        "freeswitch:8021",
  "timestamp":  "2026-03-07T10:00:00Z"
}
```

### GET /registrations

```bash
./scripts/test_api.sh regs
# or: curl http://localhost:8080/registrations
```
```json
{
  "count": 1,
  "registrations": [
    {"reg_user": "1000", "realm": "172.20.0.2", "network_ip": "143.198.60.79", ...}
  ],
  "timestamp": "2026-03-07T10:00:00Z"
}
```

### Error responses

| HTTP | Meaning |
|------|---------|
| `400` | Missing/empty `text` (TTS), non-numeric extension, or invalid `language` value |
| `404` | Extension not registered — open Zoiper first |
| `500` | TTS generation failed |
| `503` | FreeSWITCH unreachable — check `docker compose ps` |

### Run the full test suite

```bash
./scripts/test_api.sh          # all tests (health + regs + error cases + notify + tts-notify)
make api-test                  # same via Make
```

The suite runs in order:
1. `GET /health` — checks API and FreeSWITCH are ready
2. `GET /registrations` — confirms at least one extension registered
3. `POST /notify 9999` — expects 404 (not registered)
4. `POST /notify abc` — expects 400 (bad input)
5. `POST /tts-notify` (no text) — expects 400
6. `POST /notify 1000` — dispatches static WAV call, waits, prints FS log
7. `POST /tts-notify 1000` — dispatches TTS call, waits, prints FS log

### Make shortcuts

```bash
make api-build                           # build the API image
make api-up                              # start the API container
make api-health                          # GET /health
make api-notify                          # POST /notify (ext 1000)
make api-notify EXT=2000                 # POST /notify (ext 2000)
make api-tts-notify TEXT="Hello"         # POST /tts-notify (ext 1000)
make api-tts-notify EXT=2000 TEXT="Hi"   # POST /tts-notify (ext 2000)
make api-test                            # run full test suite
make api-logs                            # tail API logs
```

---

## Replacing the Notification Audio

### Static WAV (pre-recorded)
```bash
# 1. Record TTS to AIFF
say -v Samantha -r 140 "Your message here." -o /tmp/new_notification.aiff

# 2. Convert to telephony WAV (8kHz / 16-bit / mono)
afconvert -f WAVE -d LEI16@8000 -c 1 /tmp/new_notification.aiff \
  sounds/music/notification.wav
```
The file is hot-reloaded via the Docker volume mount — no restart needed.

---

## Makefile Shortcuts

```bash
# Static WAV notification (shell script)
make notify                          # send notification to ext 1000
make notify SOFTPHONE_EXT=2000       # send to a different extension
make notify-loopback                 # loopback self-test (no softphone)
make notify-call                     # raw fs_cli call to ext 1000
make notify-wait                     # auto-fire once softphone registers

# TTS notification
make api-tts-notify                              # POST /tts-notify ext 1000
make api-tts-notify TEXT="I am Oliver"           # custom message
make api-tts-notify EXT=2000 TEXT="Good morning" # custom ext + message

# Chinese TTS shortcuts
make api-tts-zh                                          # Simplified Chinese (auto-detected)
make api-tts-zh TEXT="今天天气很好，请注意出行安全。"   # custom Simplified message
make api-tts-zh-tw                                       # Traditional Chinese (Taiwan Mandarin)
make api-tts-zh-tw TEXT="您好，這是一則緊急通知。"      # custom Traditional message
make api-tts-zh-hk                                       # Cantonese (Hong Kong)
make api-tts-zh-hk EXT=2000 TEXT="你好，有緊急通知。"  # custom Cantonese, custom ext

# Run all 4 TTS languages in sequence (answer each call on Zoiper as it rings)
make api-tts-test                   # ext 1000, 20 s pause between calls
make api-tts-test EXT=2000          # different extension
make api-tts-test PAUSE_SECS=30     # longer pause (useful on slow connections)

# HTTP API
make api-build             # build API image
make api-up                # start API container
make api-health            # check health
make api-notify            # POST /notify ext 1000
make api-notify EXT=2000   # POST /notify ext 2000
make api-test              # run full test suite
make api-tts-test          # run all 4 TTS language targets in sequence
make api-logs              # tail API container logs
```

---

## Troubleshooting

> **⚠️  403 Forbidden on REGISTER — password mismatch**
>
> If Zoiper shows a warning icon (⚠️) and `show registrations` returns 0 despite Zoiper
> appearing online, FreeSWITCH is rejecting the `REGISTER` with `403 Forbidden`.
> This means the password in Zoiper does not match `default_password` in `conf/vars.xml`.
>
> **Check the real password:**
> ```bash
> grep default_password conf/vars.xml
> # e.g.  <X-PRE-PROCESS cmd="set" data="default_password=fslocal2026"/>
> ```
> **Fix:** In Zoiper → Settings → Accounts → `1000@192.168.0.78` → update password to match.
>
> The `api-tts-test` target catches this automatically and prints the correct password before aborting.

| Symptom | Likely Cause | Fix |
|---------|-------------|-----|
| Zoiper shows ⚠️ warning, `show registrations` = 0 | **403 Forbidden** — Zoiper password wrong | Check `grep default_password conf/vars.xml`; update Zoiper to match |
| Zoiper shows "Not found" for SIP UDP | Wrong hostname in Zoiper | Use Mac LAN IP, not `127.0.0.1` |
| `show registrations` returns 0 | Zoiper not registered | Check Zoiper account status; confirm hostname is `192.168.0.78` |
| Call rings but no audio for first 3 s | Post-answer stabilisation delay | Normal — audio starts 3 s after answering |
| Audio plays but very fast/slow | Sample rate mismatch | Re-encode WAV with `afconvert` using `-d LEI16@8000` |
| `Invalid ext-rtp-ip` in docker logs | Loopback IP used | Set `ext-rtp-ip` to Mac LAN IP (not `127.0.0.1`) |
| Mac LAN IP changed | DHCP reassignment | Update `ext-rtp-ip`/`ext-sip-ip` in `internal.xml`, restart container |
| `GET /health` returns 503 | API can't reach FS ESL | Check `docker compose ps`; ensure `freeswitch` container is healthy |
| `POST /notify` → 404 | Extension not registered | Open Zoiper, confirm green status |
| `POST /notify` → 503 | FreeSWITCH ESL down | Run `make status`; restart with `docker compose restart freeswitch` |
| `POST /tts-notify` → 400 | Missing or empty `text` field | Add `"text": "your message"` to the request body |
| `POST /tts-notify` → 400 | Invalid `language` value | Use one of: `auto`, `en`, `zh`, `zh-cn`, `zh-tw`, `zh-hk`, `yue` |
| `POST /tts-notify` → 500 | TTS generation failed | Check `make api-logs`; verify espeak-ng/sox are in the container |
| Chinese text pronounced as gibberish | Wrong language detected | Add `"language": "zh"` (or `"zh-tw"` / `"zh-hk"`) explicitly |
| Traditional Chinese mispronounced | opencc conversion missed | Pass `"language": "zh-tw"` or `"zh-hk"` explicitly; check `make api-logs` |
| TTS voice sounds robotic | espeak-ng limitation | Expected for offline TTS; consider Aliyun TTS for natural voice |
| `curl: (7) Connection refused` | API not running | Run `make api-up` |
