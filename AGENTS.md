# AGENTS.md — AI Agent Guide

> This file is the canonical entry point for AI agents (GitHub Copilot,
> Claude, GPT, Cursor, etc.) working in this repository.

---

## Project Summary

**FreeSWITCH Voice Notification System** — a self-contained Docker Compose
stack that programmatically places voice calls to a SIP softphone and speaks
either a pre-recorded WAV or real-time TTS text.

Primary use case: AI agents or automation systems that need to alert a human
over a real phone call rather than a chat message.

---

## Architecture

```
HTTP client / AI agent
        │
        ▼  POST /tts-notify  { "extension": "1000", "text": "..." }
┌───────────────────┐
│  fs-api  :8080    │  Flask REST API (scripts/api_server.py)
│  (Docker)         │  converts text → WAV via espeak-ng + sox
└────────┬──────────┘
         │ ESL TCP 8021
         ▼
┌───────────────────┐
│  freeswitch :5060 │  SIP/RTP server
│  (Docker)         │  dials extension, plays WAV, hangs up
└────────┬──────────┘
         │ SIP INVITE
         ▼
  Softphone (Zoiper5 / any SIP client)
```

---

## Repository Layout

| Path | Purpose |
|------|---------|
| `docker-compose.yml` | All services: `freeswitch`, `fs-api`, `tts-setup` |
| `Dockerfile` | FreeSWITCH base image customisation |
| `Makefile` | Convenience targets (`make notify`, `make api-tts-notify`) |
| `scripts/api_server.py` | **Main API** — Flask, ESL, TTS pipeline |
| `scripts/aliyun_tts.py` | Aliyun NLS TTS client |
| `scripts/generate_prompts.py` | One-shot Aliyun prompt pre-generator |
| `scripts/Dockerfile.api` | API container build |
| `scripts/Dockerfile.tts` | Aliyun TTS setup container build |
| `conf/` | FreeSWITCH XML config |
| `conf/dialplan/default/` | Call routing dialplan extensions |
| `conf/sip_profiles/internal.xml` | SIP profile (update `ext-rtp-ip` to your LAN IP) |
| `sounds/music/notification.wav` | Static WAV notification audio |
| `sounds/prompts/` | Aliyun TTS pre-generated prompts (runtime, gitignored) |
| `logs/` | FreeSWITCH logs + CDRs (runtime, gitignored) |

---

## Environment Setup

```bash
# 1. Copy and fill in credentials
cp .env.example .env
# Edit .env with your Aliyun keys (optional — only needed for Aliyun TTS)

# 2. IMPORTANT: Set your LAN IP in the SIP profile
#    Edit conf/sip_profiles/internal.xml lines 301-302:
#    <param name="ext-rtp-ip" value="YOUR_LAN_IP"/>
#    <param name="ext-sip-ip" value="YOUR_LAN_IP"/>

# 3. Start
docker compose up -d

# 4. Check health
curl http://localhost:8080/health
```

---

## API Reference

**Base URL:** `http://localhost:8080`

### `POST /tts-notify` — speak any text
```json
// Request
{ "extension": "1000", "text": "Hello, this is an AI alert.", "language": "auto" }

// Response
{ "callId": "uuid", "status": "dispatched", "extension": "1000", "tts_file": "..." }
```
Language values: `auto` (default), `en`, `zh`, `zh-cn`, `zh-tw`, `zh-hk`, `yue`

### `POST /notify` — play static WAV
```json
// Request
{ "extension": "1000" }
```

### `GET /health`
```json
{ "api": "ok", "freeswitch": "ok", "registered_endpoints": 1 }
```

### `GET /registrations`
```json
{ "registrations": [{ "user": "1000", "contact": "..." }] }
```

### `GET /notify/<callId>`
```json
{ "callId": "uuid", "active": false }
```

---

## Dialplan Extensions

| Ext | Name | Behavior |
|-----|------|----------|
| `7785` | `voice-notification` | Plays `notification.wav`, hangs up |
| `7787` | `tts-voice-notification` | Plays `${tts_file}` channel var, hangs up |
| `7771` | `aliyun-ivr-demo` | Aliyun TTS IVR demo |
| `7779` | `aliyun-prompt-test` | Plays all Aliyun TTS prompts in sequence |

---

## Common Agent Tasks

### Trigger a voice alert programmatically
```bash
curl -s -X POST http://localhost:8080/tts-notify \
  -H 'Content-Type: application/json' \
  -d '{"extension": "1000", "text": "Deployment complete. All systems nominal."}'
```

### Check if FreeSWITCH is ready
```bash
curl -s http://localhost:8080/health | python3 -c "import sys,json; d=json.load(sys.stdin); sys.exit(0 if d['freeswitch']=='ok' else 1)"
```

### Restart the stack
```bash
docker compose down && docker compose up -d
```

### View FreeSWITCH console logs
```bash
docker logs -f freeswitch
```

### Add a new dialplan extension
Create `conf/dialplan/default/NN_myextension.xml` following the pattern in
`conf/dialplan/default/04_notification_test.xml`.
Then reload: `docker exec freeswitch fs_cli -x "reloadxml"`

---

## Coding Conventions

- **Dialplan files** — XML in `conf/dialplan/default/`, prefixed `NN_name.xml`
- **API** — single Flask file `scripts/api_server.py`; all config via env vars
- **No secrets in code** — all credentials loaded from environment (`.env`)
- **TTS pipeline** — `espeak-ng` → `sox` resample to 8 kHz/16-bit/mono → WAV
- **Aliyun TTS** — one-shot at startup via `tts-setup` container; runtime via `fs-api`

---

## Security Notes

- `ClueCon` is the default FreeSWITCH ESL password — **change it in production**
  (`conf/autoload_configs/event_socket.conf.xml` + `FS_ESL_PASS` env var)
- TLS certs in `conf/tls/` are auto-generated by FreeSWITCH (gitignored)
- The ESL port `8021` is **not** exposed externally in `docker-compose.yml`
- API port `8080` is exposed on localhost only — add auth if exposing further
