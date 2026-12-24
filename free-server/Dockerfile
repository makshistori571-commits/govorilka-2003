# Govorilka 2003 — free mini-server image (stdlib-only Python app).
# Build from the workspace root:
#   docker build -f free-server/Dockerfile -t govorilka .
# Run:
#   docker run -p 8770:8770 -v ./data:/app/messenger/data govorilka
# The cassette player is intentionally NOT included: it stays on the home
# device (public player access was removed by design; PIN soda-2026 is for LAN).
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    MESSENGER_HOST=0.0.0.0 \
    MESSENGER_PORT=8770

WORKDIR /app
COPY messenger /app/messenger

WORKDIR /app/messenger
VOLUME ["/app/messenger/data"]
EXPOSE 8770

CMD ["python3", "-u", "messenger_server.py"]
