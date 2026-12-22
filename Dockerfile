FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY pyproject.toml README.md LICENSE ./
COPY src ./src

RUN pip install --no-cache-dir . \
    && groupadd --gid 10001 bridge \
    && useradd --uid 10001 --gid 10001 --home-dir /data --shell /usr/sbin/nologin bridge \
    && mkdir -p /data \
    && chown 10001:10001 /data

USER 10001:10001

ENV DATA_DIR=/data \
    PYTHONUNBUFFERED=1

VOLUME ["/data"]

ENTRYPOINT ["tg-atoll-bridge"]
CMD ["run"]
