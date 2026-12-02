import os
from urllib.parse import urlsplit


def relay_access(origin: str) -> tuple[str, str]:
    url = urlsplit(origin)
    if (
        url.scheme != "http"
        or url.hostname != "127.0.0.1"
        or not url.port
        or url.path not in ("", "/")
        or url.username
        or url.password
        or url.query
        or url.fragment
    ):
        raise ValueError("Model relay must use an explicit localhost IPv4 port")
    token = os.environ.get("BFF_D11_LAB_TOKEN", "")
    if len(token) < 32 or not token.isascii() or not token.isalnum():
        raise ValueError("BFF_D11_LAB_TOKEN must contain at least 32 alphanumeric characters")
    return origin.rstrip("/"), token
