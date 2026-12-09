import os

DEV = os.getenv("APP_ENV") == "dev"
DEFAULT_SECRETS = {
    "JWT_SECRET": "local-only-change-this-signing-key",
    "WEBHOOK_SECRET": "local-webhook-secret",
    "PROVIDER_TOKEN": "local-provider-control",
    "ADMIN_PASSWORD": "admin-booking",
}


def secret(name):
    return os.getenv(name) or (DEFAULT_SECRETS[name] if DEV else "")


def validate_secrets():
    if DEV:
        return
    invalid = [name for name, default in DEFAULT_SECRETS.items()
               if not secret(name).strip() or secret(name).strip() == default]
    if invalid:
        raise RuntimeError("Configure non-default secrets before starting Frontrow: " + ", ".join(invalid))


def flag(name, default=False):
    return os.getenv(name, str(default)).lower() == "true"
