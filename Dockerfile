FROM --platform=linux/amd64 safarov/freeswitch:latest

LABEL maintainer="FreeSWITCH + Aliyun TTS"
LABEL description="FreeSWITCH with Aliyun TTS integration for telephony IVR"

ENV DEBIAN_FRONTEND=noninteractive \
    TZ=Asia/Shanghai

# Install additional tools needed for Aliyun TTS (Alpine)
RUN apk update && apk add --no-cache \
    python3 py3-pip \
    sox ffmpeg \
    tzdata curl wget \
    bash \
    && cp /usr/share/zoneinfo/$TZ /etc/localtime \
    && echo "$TZ" > /etc/timezone

# Install Python packages for Aliyun TTS
RUN pip3 install --no-cache-dir requests

# Create required directories
RUN mkdir -p \
    /usr/share/freeswitch/sounds/custom/prompts \
    /usr/share/freeswitch/sounds/custom/music \
    /var/log/freeswitch \
    /var/lib/freeswitch/recordings \
    /etc/freeswitch

# Copy startup script
COPY scripts/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

# Copy Aliyun TTS scripts
COPY scripts/aliyun_tts.py /usr/local/bin/aliyun_tts.py
COPY scripts/generate_prompts.py /usr/local/bin/generate_prompts.py
RUN chmod +x /usr/local/bin/aliyun_tts.py /usr/local/bin/generate_prompts.py

EXPOSE 5060/udp 5060/tcp 5061/tcp 8021/tcp

ENTRYPOINT ["/entrypoint.sh"]
