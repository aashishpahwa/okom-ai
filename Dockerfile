# API and worker share one image: same package, same dependencies, different entrypoint.
# Two images would drift, and the worker imports most of what the API does anyway.
FROM python:3.11-slim

# tzdata because the send scheduler resolves workspace sending windows through zoneinfo,
# and slim images ship no system timezone database. curl is for the healthcheck.
RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata curl \
    && rm -rf /var/lib/apt/lists/*

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Dependency metadata first so the install layer caches across source-only changes.
COPY pyproject.toml README.md ./
COPY core ./core
COPY api ./api
COPY worker ./worker
COPY db ./db
COPY scripts ./scripts

RUN pip install --upgrade pip && pip install -e ".[agents]"

# Non-root: nothing here needs to write outside the image.
RUN useradd --create-home --uid 10001 okom && chown -R okom:okom /app
USER okom

EXPOSE 8000

# Overridden by the worker service in docker-compose.
CMD ["uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips=*"]
