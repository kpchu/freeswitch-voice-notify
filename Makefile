.PHONY: build up down logs verify verify-quick shell tts-generate tts-fallback clean help \
        verify-early-media early-media-loopback early-media-call early-media-probe \
        verify-notification notify-loopback notify-call notify \
        api-build api-up api-logs api-health api-notify api-tts-notify api-test \
        api-tts-zh api-tts-zh-tw api-tts-zh-hk api-tts-test

# Load .env
include .env
export

COMPOSE = docker compose

help:
	@echo "FreeSWITCH + Aliyun TTS – Make Targets"
	@echo "  build                Build TTS Docker image"
	@echo "  up                   Run TTS setup then start FreeSWITCH"
	@echo "  up-fallback          Start with fallback tone WAVs (no Aliyun API)"
	@echo "  down                 Stop all services"
	@echo "  logs                 Tail FreeSWITCH logs"
	@echo "  verify               Run full verification suite"
	@echo "  verify-quick         Run verification (skip live call)"
	@echo "  tts-generate         Regenerate prompts via Aliyun TTS API"
	@echo "  tts-fallback         Regenerate prompts (fallback tones)"
	@echo "  shell                Open fs_cli inside FreeSWITCH container"
	@echo "  list-sounds          List generated WAV prompt files"
	@echo "  test-call            Originate a test call to extension 9001"
	@echo "  verify-early-media   Run early-media verification suite (loopback probe)"
	@echo "  early-media-loopback Self-test early-media via loopback ext 7780 (no softphone)"
	@echo "  early-media-call     FS sends INVITE to softphone 1000; plays audio on answer"
	@echo "  early-media-probe    Short probe to ext 7782 (used by CI/verify)"
	@echo "--- Voice Notification (FS sends INVITE, plays audio after 200 OK) ---"
	@echo "  notify               *** Send notification to softphone (RECOMMENDED) ***"
	@echo "  verify-notification  Full notification call-flow verification (loopback)"
	@echo "  notify-loopback      Self-test: FS calls loopback sim, plays audio (no softphone)"
	@echo "  notify-call          FS sends INVITE to real softphone (SOFTPHONE_EXT=1000)"
	@echo "--- HTTP API ---"
	@echo "  api-build            Build the notification API Docker image"
	@echo "  api-up               Start the notification API container"
	@echo "  api-logs             Tail API container logs"
	@echo "  api-health           Check API + FreeSWITCH health"
	@echo "  api-notify           Trigger notification via HTTP API (EXT=1000)"
	@echo "  api-tts-notify       TTS notification – English (TEXT=... EXT=...)"
	@echo "  api-tts-zh           TTS notification – Simplified Chinese (TEXT=... EXT=...)"
	@echo "  api-tts-zh-tw        TTS notification – Traditional Chinese/Taiwan Mandarin (TEXT=... EXT=...)"
	@echo "  api-tts-zh-hk        TTS notification – Cantonese/Hong Kong (TEXT=... EXT=...)"
	@echo "  api-tts-test         Run all 4 TTS targets in sequence (answer each call in Zoiper)"
	@echo "  api-test             Run all API endpoint tests"
	@echo "  clean                Remove containers + volumes"

build:
	$(COMPOSE) build tts-setup

up: build
	$(COMPOSE) up -d
	@echo "Waiting for FreeSWITCH to be ready..."
	@sleep 5
	@docker exec freeswitch fs_cli -x "status" 2>/dev/null || echo "FreeSWITCH starting up..."

up-fallback:
	@echo "Starting with fallback WAV prompts (no Aliyun API)..."
	$(COMPOSE) run --rm -e ALIYUN_ACCESS_KEY_ID= -e ALIYUN_ACCESS_KEY_SECRET= -e ALIYUN_APP_KEY= tts-setup python3 generate_prompts.py --output-dir /sounds/prompts --fallback
	$(COMPOSE) up -d freeswitch
	@sleep 5
	@docker exec freeswitch fs_cli -x "status" 2>/dev/null || echo "FreeSWITCH starting up..."

down:
	$(COMPOSE) down

restart:
	$(COMPOSE) restart freeswitch

logs:
	docker logs -f freeswitch

verify:
	python3 scripts/verify.py --host 127.0.0.1 --esl-port 8021 --esl-pass ClueCon

verify-quick:
	python3 scripts/verify.py --host 127.0.0.1 --esl-port 8021 --esl-pass ClueCon --skip-call

tts-generate:
	@echo "Regenerating prompts via Aliyun TTS API..."
	$(COMPOSE) run --rm tts-setup python3 generate_prompts.py --output-dir /sounds/prompts

tts-fallback:
	@echo "Regenerating fallback tone WAV prompts..."
	$(COMPOSE) run --rm tts-setup python3 generate_prompts.py --output-dir /sounds/prompts --fallback

shell:
	docker exec -it freeswitch fs_cli

bash:
	docker exec -it freeswitch bash || docker exec -it freeswitch sh

status:
	docker exec freeswitch fs_cli -x "status"
	docker exec freeswitch fs_cli -x "sofia status"

list-sounds:
	docker volume inspect freeswitch2_prompts 2>/dev/null || true
	ls -lh sounds/prompts/ 2>/dev/null || docker run --rm -v freeswitch2_prompts:/p alpine ls -lh /p/ 2>/dev/null

check-wav:
	@echo "Validating WAV files via Docker volume..."
	@docker run --rm -v freeswitch2_prompts:/prompts alpine sh -c "ls -lh /prompts/"

reload-dialplan:
	docker exec freeswitch fs_cli -x "reloadxml"

test-call:
	@echo "Originating test call to extension 9001 (prompt playback)..."
	docker exec freeswitch fs_cli -x \
		"originate {ignore_early_media=true}loopback/9001/default &park()"

# ── Voice Notification targets ─────────────────────────────────────────
# Scenario: FS sends INVITE -> softphone 200 OK -> FS plays audio -> hangup

# Primary test command — register Zoiper first, then run this
notify:
	chmod +x scripts/notify.sh
	./scripts/notify.sh $(or $(SOFTPHONE_EXT),1000)

verify-notification:
	python3 scripts/verify_notification.py --container freeswitch --skip-softphone

verify-notification-softphone:
	python3 scripts/verify_notification.py --container freeswitch --softphone $(or $(SOFTPHONE_EXT),1000)

notify-loopback:
	chmod +x scripts/test_notification.sh
	./scripts/test_notification.sh loopback

notify-call:
	chmod +x scripts/test_notification.sh
	./scripts/test_notification.sh call $(or $(SOFTPHONE_EXT),1000)

notify-wait:
	chmod +x scripts/wait_and_notify.sh
	./scripts/wait_and_notify.sh $(or $(SOFTPHONE_EXT),1000)

# ── HTTP Notification API targets ─────────────────────────────────────────────
api-build:
	$(COMPOSE) build api

api-up:
	$(COMPOSE) up -d api

api-logs:
	docker logs -f fs-api

api-health:
	curl -s http://localhost:8080/health | python3 -m json.tool

api-notify:
	curl -s -X POST http://localhost:8080/notify \
	  -H 'Content-Type: application/json' \
	  -d '{"extension": "$(or $(EXT),1000)"}' | python3 -m json.tool

api-tts-notify:
	curl -s -X POST http://localhost:8080/tts-notify \
	  -H 'Content-Type: application/json' \
	  -d '{"extension": "$(or $(EXT),1000)", "text": "$(or $(TEXT),Hello. This is a TTS test from FreeSWITCH.)"}' | python3 -m json.tool

## Chinese TTS shortcuts (language auto-detected from text; override with LANG=)
api-tts-zh:
	curl -s -X POST http://localhost:8080/tts-notify \
	  -H 'Content-Type: application/json' \
	  -d '{"extension": "$(or $(EXT),1000)", "text": "$(or $(TEXT),你好，这是一条来自FreeSWITCH的语音通知。)", "language": "zh"}' | python3 -m json.tool

api-tts-zh-tw:
	curl -s -X POST http://localhost:8080/tts-notify \
	  -H 'Content-Type: application/json' \
	  -d '{"extension": "$(or $(EXT),1000)", "text": "$(or $(TEXT),您好，這是一則來自FreeSWITCH的語音通知。)", "language": "zh-tw"}' | python3 -m json.tool

api-tts-zh-hk:
	curl -s -X POST http://localhost:8080/tts-notify \
	  -H 'Content-Type: application/json' \
	  -d '{"extension": "$(or $(EXT),1000)", "text": "$(or $(TEXT),你好，呢係FreeSWITCH嘅語音通知。)", "language": "zh-hk"}' | python3 -m json.tool

## Run all 4 TTS targets in sequence; answer each call in Zoiper
## PAUSE_SECS controls the gap between calls (default 20)
api-tts-test:
	@EXT=$(or $(EXT),1000); PAUSE=$(or $(PAUSE_SECS),20); \
	echo "=================================================="; \
	echo " TTS sequential test – ext $$EXT (pause $${PAUSE}s)"; \
	echo "=================================================="; \
	echo ""; \
	$(MAKE) --no-print-directory _tts-check-reg EXT=$$EXT || exit 1; \
	echo ""; \
	echo "[1/4] English"; \
	$(MAKE) --no-print-directory api-tts-notify EXT=$$EXT; \
	echo "      → answer call in Zoiper, waiting $${PAUSE}s ..."; \
	sleep $$PAUSE; \
	echo ""; \
	echo "[2/4] Simplified Chinese (zh)"; \
	$(MAKE) --no-print-directory api-tts-zh EXT=$$EXT; \
	echo "      → answer call in Zoiper, waiting $${PAUSE}s ..."; \
	sleep $$PAUSE; \
	echo ""; \
	echo "[3/4] Traditional Chinese / Taiwan Mandarin (zh-tw)"; \
	$(MAKE) --no-print-directory api-tts-zh-tw EXT=$$EXT; \
	echo "      → answer call in Zoiper, waiting $${PAUSE}s ..."; \
	sleep $$PAUSE; \
	echo ""; \
	echo "[4/4] Cantonese / Hong Kong (zh-hk)"; \
	$(MAKE) --no-print-directory api-tts-zh-hk EXT=$$EXT; \
	echo "      → answer call in Zoiper, waiting $${PAUSE}s ..."; \
	sleep $$PAUSE; \
	echo ""; \
	echo "=================================================="; \
	echo " All 4 TTS calls dispatched."; \
	echo "=================================================="

# Internal helper – abort if extension is not registered
_tts-check-reg:
	@EXT=$(or $(EXT),1000); \
	result=$$(docker exec freeswitch fs_cli -x "show registrations" 2>/dev/null); \
	if echo "$$result" | grep -q "^$$EXT,"; then \
	  echo "✓ Extension $$EXT is registered."; \
	else \
	  echo "✗ Extension $$EXT is NOT registered."; \
	  echo "  Fix: open Zoiper and ensure it shows a green status."; \
	  pw=$$(sed -n 's/.*default_password=\([^"]*\).*/\1/p' conf/vars.xml | head -1); \
	  echo "  Hint: password is '$$pw' (from conf/vars.xml)"; \
	  exit 1; \
	fi

api-test:
	chmod +x scripts/test_api.sh
	./scripts/test_api.sh all $(or $(EXT),1000)

# ── Cleanup ──────────────────────────────────────────────────────────────
clean:
	$(COMPOSE) down --volumes --remove-orphans
	@echo "Cleaned all containers and volumes."

