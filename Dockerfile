FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:$PATH"
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv
WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY . .
# settings refuse to load without these in production; dummies are enough to collect static files
RUN DJANGO_SECRET_KEY=build REDIS_URL=redis://build EMAIL_HOST_USER=build EMAIL_HOST_PASSWORD=build \
    python manage.py collectstatic --noinput

RUN useradd --uid 10001 --no-create-home app && mkdir /data && chown app /data
USER app
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:8000/login/', headers={'Host': 'scheduling-doctors.online', 'X-Forwarded-Proto': 'https'}))"
CMD ["sh", "-c", "python manage.py migrate --noinput && exec daphne -b 0.0.0.0 -p 8000 config.asgi:application"]
