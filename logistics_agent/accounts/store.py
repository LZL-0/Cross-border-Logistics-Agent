# -*- coding: utf-8 -*-
"""三级账户存储：super_admin（超级管理员）/ admin（管理员）/ normal（普通用户）。

- 账户：data/accounts/accounts.json，口令只存 PBKDF2-SHA256 哈希，不存明文；
- 会话：data/accounts/sessions.json，token → 账户 + 过期时间（默认 12 小时）；
- 归属：data/accounts/session_owner.jsonl，session_id → 账户，供绩效考核回溯；
- 并发：所有写盘都走 catalog.file_lock，避免多请求同时写坏 JSON。

匿名访问视同 normal，沿用现有全部能力，不强制登录。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import time

from config import ACCOUNT_TOKEN_TTL, PATHS, SUPER_ADMIN_PASSWORD, SUPER_ADMIN_USER
from logistics_agent.tools.catalog import file_lock

ACCOUNT_DIR = PATHS["data"] / "accounts"
ACCOUNTS_FILE = ACCOUNT_DIR / "accounts.json"
SESSIONS_FILE = ACCOUNT_DIR / "sessions.json"
OWNER_FILE = ACCOUNT_DIR / "session_owner.jsonl"
BOOTSTRAP_FILE = ACCOUNT_DIR / "bootstrap_secret.txt"

ROLES = ("super_admin", "admin", "normal")
ROLE_NAMES = {"super_admin": "超级管理员", "admin": "管理员", "normal": "普通用户"}
USERNAME_RE = re.compile(r"^[a-z][a-z0-9_.-]{2,23}$")
MIN_PASSWORD = 8
_ITER = 120_000

# 登录失败限速：同一用户名 10 分钟内错 5 次后暂时锁定
_FAILS: dict[str, list] = {}
_FAIL_LIMIT = 5
_FAIL_WINDOW = 600

ACCOUNT_DIR.mkdir(parents=True, exist_ok=True)


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _ts() -> float:
    return time.time()


def _read_json(path, default):
    if not path.exists() or path.stat().st_size == 0:
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return default


def _write_json(path, data) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


# ------------------------- 口令 -------------------------


def hash_password(password: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), _ITER).hex()
    return f"pbkdf2_sha256${_ITER}${salt}${digest}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iter_text, salt, digest = str(stored).split("$")
        if algo != "pbkdf2_sha256":
            return False
        got = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt.encode("utf-8"), int(iter_text)
        ).hex()
        return secrets.compare_digest(got, digest)
    except (ValueError, TypeError):
        return False


# ------------------------- 账户 -------------------------


def _read_accounts() -> dict:
    data = _read_json(ACCOUNTS_FILE, {"accounts": []})
    if not isinstance(data, dict):
        data = {"accounts": []}
    data.setdefault("accounts", [])
    return data


def public_account(account: dict | None) -> dict | None:
    """对外返回：去掉口令哈希等敏感字段。"""
    if not account:
        return None
    return {
        "username": account.get("username", ""),
        "role": account.get("role", "normal"),
        "role_name": ROLE_NAMES.get(account.get("role", "normal"), ""),
        "display": account.get("display", ""),
        "status": account.get("status", "active"),
        "created_at": account.get("created_at", ""),
        "created_by": account.get("created_by", ""),
        "note": account.get("note", ""),
    }


def _new_account(username: str, password: str, role: str, display: str, created_by: str, note: str) -> dict:
    return {
        "id": "u_" + secrets.token_hex(6),
        "username": username,
        "role": role,
        "display": display or username,
        "password_hash": hash_password(password),
        "status": "active",
        "created_at": _now(),
        "created_by": created_by or "system",
        "note": (note or "")[:120],
    }


def ensure_bootstrap() -> dict | None:
    """首次启动创建超级管理员；已存在则什么都不做。

    口令优先取 .env 的 SUPER_ADMIN_PASSWORD；没配置就随机生成，
    写入 data/accounts/bootstrap_secret.txt 并在返回值里提示路径。
    """
    with file_lock(ACCOUNTS_FILE):
        data = _read_accounts()
        exists = any(
            a.get("role") == "super_admin" and a.get("status") == "active"
            for a in data["accounts"]
        )
        if exists:
            return None

        username = (SUPER_ADMIN_USER or "superadmin").strip().lower()
        password = SUPER_ADMIN_PASSWORD
        generated = False
        if not password:
            password = secrets.token_urlsafe(12)
            generated = True
            BOOTSTRAP_FILE.write_text(
                f"用户名：{username}\n口令：{password}\n生成时间：{_now()}\n"
                "（把这两行写进 .env 的 SUPER_ADMIN_USER / SUPER_ADMIN_PASSWORD 后可删本文件）\n",
                encoding="utf-8",
            )

        account = _new_account(username, password, "super_admin", "超级管理员", "bootstrap", "首次启动自动创建")
        data["accounts"].append(account)
        _write_accounts(data)
        return {
            "username": username,
            "generated": generated,
            "secret_file": str(BOOTSTRAP_FILE) if generated else "",
        }


def _write_accounts(data: dict) -> None:
    _write_json(ACCOUNTS_FILE, data)


def list_accounts(role: str | None = None, status: str | None = None) -> list[dict]:
    data = _read_accounts()
    rows = data["accounts"]
    if role:
        rows = [a for a in rows if a.get("role") == role]
    if status:
        rows = [a for a in rows if a.get("status", "active") == status]
    return [public_account(a) for a in rows]


def get_account(username: str) -> dict | None:
    name = (username or "").strip().lower()
    if not name:
        return None
    for account in _read_accounts()["accounts"]:
        if account.get("username", "").lower() == name:
            return account
    return None


def create_account(
    username: str,
    password: str,
    role: str,
    display: str = "",
    created_by: str = "",
    note: str = "",
) -> tuple[dict | None, str]:
    """创建子账户：只允许创建 admin / normal，super_admin 全局唯一。"""
    username = (username or "").strip().lower()
    if not USERNAME_RE.match(username):
        return None, "用户名需为 3-24 位小写字母/数字/下划线/点/横线，且以字母开头"
    if role not in ("admin", "normal"):
        return None, "只能创建 admin（管理员）或 normal（普通用户）子账户"
    if len(password or "") < MIN_PASSWORD:
        return None, f"口令至少 {MIN_PASSWORD} 位"

    with file_lock(ACCOUNTS_FILE):
        data = _read_accounts()
        if any(a.get("username", "").lower() == username for a in data["accounts"]):
            return None, f"用户名已存在：{username}"
        account = _new_account(username, password, role, display, created_by, note)
        data["accounts"].append(account)
        _write_accounts(data)
    return public_account(account), ""


def set_status(username: str, status: str, operator: str = "") -> tuple[dict | None, str]:
    if status not in ("active", "disabled"):
        return None, "状态只能是 active 或 disabled"
    with file_lock(ACCOUNTS_FILE):
        data = _read_accounts()
        target = next(
            (a for a in data["accounts"] if a.get("username", "").lower() == (username or "").lower()),
            None,
        )
        if not target:
            return None, f"账户不存在：{username}"
        if target.get("role") == "super_admin" and status == "disabled":
            return None, "不能停用超级管理员账户"
        target["status"] = status
        target["status_changed_at"] = _now()
        target["status_changed_by"] = operator
        _write_accounts(data)
        if status == "disabled":
            _revoke_user_sessions(target.get("username", ""))
    return public_account(target), ""


def reset_password(username: str, new_password: str, operator: str = "") -> tuple[dict | None, str]:
    if len(new_password or "") < MIN_PASSWORD:
        return None, f"口令至少 {MIN_PASSWORD} 位"
    with file_lock(ACCOUNTS_FILE):
        data = _read_accounts()
        target = next(
            (a for a in data["accounts"] if a.get("username", "").lower() == (username or "").lower()),
            None,
        )
        if not target:
            return None, f"账户不存在：{username}"
        target["password_hash"] = hash_password(new_password)
        target["password_changed_at"] = _now()
        target["password_changed_by"] = operator
        _write_accounts(data)
    _revoke_user_sessions(username)
    return public_account(target), ""


# ------------------------- 登录 / 会话 -------------------------


def _check_rate(username: str) -> str:
    record = _FAILS.get(username)
    if not record:
        return ""
    count, first = record
    if _ts() - first > _FAIL_WINDOW:
        _FAILS.pop(username, None)
        return ""
    if count >= _FAIL_LIMIT:
        left = int(_FAIL_WINDOW - (_ts() - first))
        return f"连续登录失败次数过多，请 {max(1, left // 60)} 分钟后再试"
    return ""


def _mark_fail(username: str) -> None:
    count, first = _FAILS.get(username, (0, _ts()))
    if _ts() - first > _FAIL_WINDOW:
        count, first = 0, _ts()
    _FAILS[username] = (count + 1, first)


def authenticate(username: str, password: str) -> tuple[dict | None, str]:
    name = (username or "").strip().lower()
    blocked = _check_rate(name)
    if blocked:
        return None, blocked
    account = get_account(name)
    if not account or not verify_password(password or "", account.get("password_hash", "")):
        _mark_fail(name)
        return None, "用户名或口令不正确"
    if account.get("status", "active") != "active":
        return None, "账户已被停用，请联系超级管理员"
    _FAILS.pop(name, None)
    return account, ""


def _read_sessions() -> dict:
    data = _read_json(SESSIONS_FILE, {"sessions": []})
    if not isinstance(data, dict):
        data = {"sessions": []}
    data.setdefault("sessions", [])
    return data


def issue_token(account: dict) -> str:
    token = secrets.token_urlsafe(24)
    with file_lock(SESSIONS_FILE):
        data = _read_sessions()
        alive = [s for s in data["sessions"] if float(s.get("expires_at", 0)) > _ts()]
        alive.append(
            {
                "token": token,
                "username": account.get("username", ""),
                "role": account.get("role", "normal"),
                "created_at": _ts(),
                "expires_at": _ts() + ACCOUNT_TOKEN_TTL,
            }
        )
        data["sessions"] = alive
        _write_json(SESSIONS_FILE, data)
    return token


def resolve_token(token: str | None) -> dict | None:
    token = (token or "").strip()
    if not token:
        return None
    for session in _read_sessions()["sessions"]:
        if not secrets.compare_digest(str(session.get("token", "")), token):
            continue
        if float(session.get("expires_at", 0)) <= _ts():
            return None
        account = get_account(session.get("username", ""))
        if not account or account.get("status", "active") != "active":
            return None
        return account
    return None


def revoke_token(token: str | None) -> bool:
    token = (token or "").strip()
    if not token:
        return False
    with file_lock(SESSIONS_FILE):
        data = _read_sessions()
        before = len(data["sessions"])
        data["sessions"] = [s for s in data["sessions"] if str(s.get("token", "")) != token]
        _write_json(SESSIONS_FILE, data)
    return len(data["sessions"]) < before


def _revoke_user_sessions(username: str) -> None:
    with file_lock(SESSIONS_FILE):
        data = _read_sessions()
        data["sessions"] = [
            s for s in data["sessions"] if s.get("username", "").lower() != (username or "").lower()
        ]
        _write_json(SESSIONS_FILE, data)


def record_session(session_id: str, account: dict) -> None:
    """把会话归属到账户，绩效考核按会话过滤遥测。匿名请求不记录。"""
    if not session_id or not account:
        return
    line = {
        "session_id": str(session_id)[:40],
        "username": account.get("username", ""),
        "role": account.get("role", "normal"),
        "ts": _now(),
    }
    with file_lock(OWNER_FILE):
        with open(OWNER_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")


def session_owners(days: int | None = None) -> dict[str, str]:
    """session_id → username；同一会话以最后一次记录为准。"""
    if not OWNER_FILE.exists():
        return {}
    cutoff = 0.0
    if days:
        cutoff = _ts() - max(1, int(days)) * 86400
    mapping: dict[str, str] = {}
    for line in OWNER_FILE.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        try:
            stamp = time.mktime(time.strptime(row.get("ts", ""), "%Y-%m-%d %H:%M:%S"))
        except (ValueError, TypeError):
            stamp = 0.0
        if cutoff and stamp < cutoff:
            continue
        mapping[str(row.get("session_id", ""))] = str(row.get("username", ""))
    return mapping


def summary() -> dict:
    rows = list_accounts()
    by_role = {role: 0 for role in ROLES}
    for row in rows:
        by_role[row["role"]] = by_role.get(row["role"], 0) + 1
    return {
        "total": len(rows),
        "active": len([r for r in rows if r["status"] == "active"]),
        "by_role": by_role,
        "roles": [{"role": r, "name": ROLE_NAMES[r]} for r in ROLES],
    }


__all__ = [
    "ROLES",
    "ROLE_NAMES",
    "authenticate",
    "create_account",
    "ensure_bootstrap",
    "get_account",
    "hash_password",
    "issue_token",
    "list_accounts",
    "public_account",
    "record_session",
    "reset_password",
    "resolve_token",
    "revoke_token",
    "session_owners",
    "set_status",
    "summary",
    "verify_password",
]
