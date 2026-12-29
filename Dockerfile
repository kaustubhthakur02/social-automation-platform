FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.7 /uv /usr/local/bin/uv
ENV PYTHONUNBUFFERED=1 UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app

# Pillow needs fribidi to join Hindi and Marathi letters on the slides. FFmpeg makes the Reels
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg libfribidi0 && rm -rf /var/lib/apt/lists/*

# Packages first: Docker reuses this layer until uv.lock changes
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project

COPY src ./src
RUN uv sync --locked --no-dev --no-editable
COPY alembic.ini ./
COPY migrations ./migrations
COPY scripts ./scripts

ENV PATH="/app/.venv/bin:$PATH"
# The media volume takes over this folder's owner, so the app may write to it
RUN useradd --no-create-home app && mkdir media && chown app media
USER app

# Apply migrations, then start. One worker: the login limiter counts wrong passwords in memory.
# Trusting every proxy address is safe because only Caddy can reach this container from outside,
# and Caddy replaces any X-Forwarded-For a visitor sends.
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips '*'"]
