FROM python:3.12-slim-bookworm

RUN useradd --system --create-home --home-dir /var/lib/switchbay-sync --shell /usr/sbin/nologin sync \
    && mkdir -p /var/lib/switchbay-sync \
    && chown sync:sync /var/lib/switchbay-sync

WORKDIR /opt/switchbay
COPY src/switchbay /opt/switchbay/switchbay

# Pins match the versions locked for the app. SQLite is the default
# store, so Postgres and S3 clients are not installed here.
RUN pip install --no-cache-dir --disable-pip-version-check \
    "aiohttp==3.14.3" \
    "cryptography==50.0.2" \
    "idna==3.19" \
    "truststore==0.10.4"

ENV PYTHONPATH=/opt/switchbay \
    PYTHONUNBUFFERED=1 \
    SWITCHBAY_SYNC_DATA=/var/lib/switchbay-sync

USER sync
VOLUME ["/var/lib/switchbay-sync"]
EXPOSE 8443
ENTRYPOINT ["python", "-m", "switchbay", "sync-server"]
CMD ["--host", "0.0.0.0", "--port", "8443", "--data", "/var/lib/switchbay-sync"]
