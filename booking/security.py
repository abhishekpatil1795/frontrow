import hashlib
import hmac
import os
from ipaddress import ip_address, ip_network

from booking.config import DEV

PROXY_SECRET = os.getenv("FRONTROW_PROXY_SECRET", "")
TRUSTED_PROXY_COUNT = int(os.getenv("TRUSTED_PROXY_COUNT", "0"))
FORWARDED_ALLOW_IPS = tuple(
    value.strip() for value in os.getenv("FORWARDED_ALLOW_IPS", "").split(",") if value.strip()
)
PROXY_NETWORKS = tuple(ip_network(value, strict=False) for value in FORWARDED_ALLOW_IPS if value != "*")
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; "
        "object-src 'none'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
}
if not DEV:
    SECURITY_HEADERS["Strict-Transport-Security"] = "max-age=31536000"


def client_ip(request):
    peer = request.client.host if request.client else "unknown"
    if PROXY_SECRET and hmac.compare_digest(
            request.headers.get("x-frontrow-proxy-key", "").encode(), PROXY_SECRET.encode()):
        try:
            return str(ip_address(request.headers.get("x-frontrow-client-ip", "")))
        except ValueError:
            pass
    if not TRUSTED_PROXY_COUNT:
        return peer
    try:
        trusted = "*" in FORWARDED_ALLOW_IPS or any(ip_address(peer) in network for network in PROXY_NETWORKS)
        if trusted:
            chain = ",".join(request.headers.getlist("x-forwarded-for")).split(",")
            if len(chain) >= TRUSTED_PROXY_COUNT:
                return str(ip_address(chain[-TRUSTED_PROXY_COUNT].strip()))
    except ValueError:
        pass
    return peer


def ip_key(request):
    return hashlib.sha256(client_ip(request).encode()).hexdigest()
