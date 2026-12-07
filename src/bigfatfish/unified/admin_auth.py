"""Private password credentials and restart-safe admin sessions."""

from __future__ import annotations

import base64
import getpass
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass
from pathlib import Path

from ..files import atomic_write, private_dir, read_private

AUTH_VERSION = 1
DEFAULT_USERNAME = "admin"
MIN_PASSWORD = 12
MAX_PASSWORD = 128
SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32
MAX_SESSIONS = 32
SESSION_SECONDS = 12 * 60 * 60
REMEMBER_SECONDS = 30 * 24 * 60 * 60


def _encode(value: bytes) -> str:
    return base64.b64encode(value).decode("ascii")


def _decode(value: str) -> bytes:
    return base64.b64decode(value, validate=True)


def _token(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _hash_password(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=n,
        r=r,
        p=p,
        dklen=SCRYPT_DKLEN,
        maxmem=64 * 1024 * 1024,
    )


@dataclass(frozen=True)
class AdminCredentials:
    username: str
    salt: bytes
    password_hash: bytes
    n: int
    r: int
    p: int
    secret: bytes
    epoch: int

    @classmethod
    def create(cls, username: str, password: str, *, epoch: int = 1) -> AdminCredentials:
        if not 1 <= len(username) <= 32 or any(
            not (character.isalnum() or character in "_.-") for character in username
        ):
            raise ValueError("用户名只能包含字母、数字、下划线、点或短横线，长度 1–32")
        if not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
            raise ValueError(f"密码长度必须为 {MIN_PASSWORD}–{MAX_PASSWORD} 个字符")
        salt = secrets.token_bytes(16)
        return cls(
            username=username,
            salt=salt,
            password_hash=_hash_password(password, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P),
            n=SCRYPT_N,
            r=SCRYPT_R,
            p=SCRYPT_P,
            secret=secrets.token_bytes(32),
            epoch=epoch,
        )

    @classmethod
    def from_json(cls, raw: str) -> AdminCredentials:
        data = json.loads(raw)
        if not isinstance(data, dict) or data.get("version") != AUTH_VERSION:
            raise ValueError("管理密码配置版本无效")
        username = str(data["username"])
        salt = _decode(str(data["salt"]))
        password_hash = _decode(str(data["hash"]))
        secret = _decode(str(data["secret"]))
        n, r, p = int(data["n"]), int(data["r"]), int(data["p"])
        if (
            not 1 <= len(username) <= 32
            or len(salt) != 16
            or len(password_hash) != SCRYPT_DKLEN
            or len(secret) != 32
            or not 2**14 <= n <= 2**20
            or not 1 <= r <= 16
            or not 1 <= p <= 4
        ):
            raise ValueError("管理密码配置字段无效")
        return cls(
            username=username,
            salt=salt,
            password_hash=password_hash,
            n=n,
            r=r,
            p=p,
            secret=secret,
            epoch=int(data["epoch"]),
        )

    def to_json(self) -> str:
        return json.dumps(
            {
                "version": AUTH_VERSION,
                "username": self.username,
                "salt": _encode(self.salt),
                "hash": _encode(self.password_hash),
                "n": self.n,
                "r": self.r,
                "p": self.p,
                "secret": _encode(self.secret),
                "epoch": self.epoch,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )

    def verify(self, password: str) -> bool:
        if not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
            return False
        candidate = _hash_password(password, self.salt, self.n, self.r, self.p)
        return hmac.compare_digest(candidate, self.password_hash)


def load_credentials(path: Path) -> AdminCredentials | None:
    try:
        raw = read_private(path)
    except FileNotFoundError:
        return None
    try:
        return AdminCredentials.from_json(raw)
    except (KeyError, TypeError, OverflowError):
        raise ValueError("管理密码配置字段无效") from None


def write_credentials(path: Path, credentials: AdminCredentials) -> None:
    private_dir(path.parent)
    atomic_write(path, credentials.to_json())


def sessions_path(auth_file: Path) -> Path:
    return auth_file.with_name("admin-sessions.json")


def set_password(auth_file: Path, username: str | None = None) -> str:
    """Interactively initialize or replace the local admin password."""
    try:
        previous = load_credentials(auth_file)
    except (OSError, ValueError):
        previous = None
    default = username or (previous.username if previous else DEFAULT_USERNAME)
    entered = input(f"用户名 [{default}]: ").strip() or default
    password = getpass.getpass(f"新密码（至少 {MIN_PASSWORD} 位）: ")
    confirm = getpass.getpass("再次输入密码: ")
    if password != confirm:
        raise ValueError("两次输入的密码不一致")
    credentials = AdminCredentials.create(
        entered, password, epoch=(previous.epoch + 1 if previous else 1)
    )
    write_credentials(auth_file, credentials)
    return credentials.username


class AdminSessions:
    """Persist only token hashes; the raw cookie token never reaches disk."""

    def __init__(self, path: Path):
        self.path = path
        self.items: dict[str, dict] = {}
        self._load()

    def _load(self) -> None:
        try:
            raw = read_private(self.path)
        except (OSError, ValueError):
            return
        try:
            data = json.loads(raw)
            sessions = data.get("sessions", {}) if isinstance(data, dict) else {}
            if not isinstance(sessions, dict):
                return
            for key, value in sessions.items():
                if (
                    isinstance(key, str)
                    and isinstance(value, dict)
                    and isinstance(value.get("expires"), (int, float))
                    and isinstance(value.get("csrf"), str)
                    and isinstance(value.get("epoch"), (int, str))
                    and value.get("method", "password") in {"password", "legacy_key"}
                ):
                    self.items[key] = value
        except (OSError, ValueError, TypeError):
            return

    def _save(self) -> None:
        private_dir(self.path.parent)
        atomic_write(
            self.path,
            json.dumps({"version": 1, "sessions": self.items}, separators=(",", ":")),
        )

    def _clean(self, now: float) -> bool:
        expired = [key for key, value in self.items.items() if value["expires"] <= now]
        for key in expired:
            self.items.pop(key, None)
        return bool(expired)

    def add(
        self,
        token: str,
        csrf: str,
        *,
        seconds: int,
        epoch: int | str,
        username: str,
        remember: bool,
        method: str = "password",
        now: float | None = None,
    ) -> None:
        current = time.time() if now is None else now
        self._clean(current)
        while len(self.items) >= MAX_SESSIONS:
            oldest = min(self.items, key=lambda key: self.items[key]["expires"])
            self.items.pop(oldest, None)
        self.items[_token(token)] = {
            "expires": current + seconds,
            "csrf": csrf,
            "epoch": epoch,
            "username": username,
            "remember": remember,
            "method": method,
        }
        self._save()

    def get(
        self, token: str, *, epoch: int | str, legacy_enabled: bool = True, now: float | None = None
    ) -> str | None:
        current = time.time() if now is None else now
        changed = self._clean(current)
        entry = self.items.get(_token(token))
        if (
            entry is None
            or entry["epoch"] != epoch
            or (not legacy_enabled and entry.get("method") == "legacy_key")
        ):
            if changed:
                self._save()
            return None
        if changed:
            self._save()
        return str(entry["csrf"])

    def remove(self, token: str) -> None:
        if self.items.pop(_token(token), None) is not None:
            self._save()
