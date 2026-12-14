# syntax=docker/dockerfile:1
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN --mount=type=secret,id=proxy_ca,target=/run/proxy-ca.pem \
    if [ -f /run/proxy-ca.pem ]; then export PIP_CERT=/run/proxy-ca.pem; fi; \
    pip install --no-cache-dir -r requirements.txt
RUN groupadd --system --gid 10001 frontrow \
    && useradd --system --uid 10001 --gid frontrow frontrow \
    && install -d -o frontrow -g frontrow /data
COPY --chown=frontrow:frontrow . .
USER frontrow
CMD ["bash", "deploy/start-cloud-run.sh", "web"]
