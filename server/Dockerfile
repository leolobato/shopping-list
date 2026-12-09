FROM python:3.12-slim

# Pinned: bump deliberately (matches the uv used to write uv.lock).
COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable \
    && rm /usr/local/bin/uv \
    && groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid 10001 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin app

# build commit, optional: docker build --build-arg GIT_COMMIT=$(git rev-parse --short HEAD) .
ARG GIT_COMMIT=unknown
ENV GIT_COMMIT=$GIT_COMMIT

# PUBLIC_BASE_URL, SMTP_*, ADMIN_EMAILS, FORWARDED_ALLOW_IPS, ... come from the container environment.
# The app code is root-owned and read-only to the app user; only /data (the volume) must be writable by uid 10001:
#   chown -R 10001:10001 <host data directory>
# Nothing fixes ownership at runtime (no root entrypoint).
ENV DATA_DIR=/data
USER 10001:10001
EXPOSE 8080

CMD ["/app/.venv/bin/shopping-server"]
