#!/usr/bin/env python3
"""Говорилка - a small VK/ICQ-style messenger for the local network.

Stdlib only: http.server + sqlite3 + long polling. No calls, no external
services. Chats, group rooms, files, statuses, read receipts, typing and
notifications are handled here; the UI lives in web/.

Run:
    python3 messenger_server.py
    # http://127.0.0.1:8770

Environment:
    MESSENGER_HOST   bind address (default 0.0.0.0)
    MESSENGER_PORT   port (default 8770; falls back to PORT)
    MESSENGER_DATA   data directory (default ./data)
    GOVORILKA_KEEPALIVE_URL  outbound ping URL (Railway Free stays awake on
                     outbound traffic; on Railway defaults to the public
                     Worker ping, set "off" to disable)
"""
from __future__ import annotations

import email.utils
import gzip
import datetime
import hashlib
import http.client
import json
import mimetypes
import os
import re
import secrets
import shutil
import sqlite3
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
from contextlib import contextmanager
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse
from xml.etree import ElementTree as ET

HOST = os.environ.get("MESSENGER_HOST", "0.0.0.0")
# PaaS hosts (Render, Fly.io, Railway) inject PORT; MESSENGER_PORT wins.
PORT = int(os.environ.get("MESSENGER_PORT") or os.environ.get("PORT") or "8770")
ROOT = Path(__file__).resolve().parent
WEB = ROOT / "web"
DATA = Path(os.environ.get("MESSENGER_DATA", str(ROOT / "data")))
DB_PATH = DATA / "messenger.db"
UPLOADS = DATA / "uploads"
MEDIA = DATA / "media"
PUBLICS_DIR = DATA / "publics"

# Maintenance ("Технические шоколадки") mode: while we update the site, the
# server serves a retro window page instead of the messenger. Enabled by the
# GOVORILKA_MAINTENANCE env var or a `maintenance` flag file in the data dir
# (any content other than "", "off", "0", "false", "no"). Toggling the file
# on the hosting volume switches the mode instantly, no restart needed.
MAINTENANCE_FILE = DATA / "maintenance"
MAINTENANCE_ENV = os.environ.get("GOVORILKA_MAINTENANCE", "").strip().lower()


def is_maintenance() -> bool:
    if MAINTENANCE_ENV in {"1", "on", "true", "yes"}:
        return True
    try:
        content = MAINTENANCE_FILE.read_text(encoding="utf-8", errors="replace").strip().lower()
    except OSError:
        return False
    return content not in {"", "off", "0", "false", "no"}


MAINTENANCE_PAGE = """<!doctype html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Говорилка 2003 · Технические шоколадки</title>
<style>
  body { margin: 0; min-height: 100vh; display: grid; place-items: center;
    background: #3a6ea5; font: 13px Tahoma, Verdana, sans-serif; color: #000;
    padding: 16px; box-sizing: border-box; }
  .win { width: min(520px, 100%); background: #ece9d8; border: 2px outset #f5f2e4;
    box-shadow: 4px 4px 0 rgba(0, 0, 0, 0.35); }
  .title { background: linear-gradient(90deg, #000080, #1084d0); color: #fff;
    font-weight: bold; padding: 5px 10px; }
  .body { padding: 18px 16px 14px; text-align: center; }
  h1 { font-size: 18px; margin: 0 0 10px; color: #7a0c12; }
  p { margin: 0 0 10px; line-height: 1.5; }
  .choc { display: inline-block; margin: 2px 0 12px; }
  .choc i { display: inline-block; width: 22px; height: 22px; background: #6b3a1f;
    border: 2px outset #a06a42; margin: 1px; }
  .hint { font-size: 11px; color: #555; }
</style></head><body>
<main class="win">
  <div class="title">Говорилка 2003 — Технические шоколадки</div>
  <div class="body">
    <span class="choc"><i></i><i></i><i></i><i></i><i></i><i></i></span>
    <h1>Технические шоколадки на сервере</h1>
    <p>Мы обновляем Говорилку — совсем чуть-чуть.<br>
    Сообщения, фото и паблики на месте: страница сама вернётся,
    как только работы закончатся.</p>
    <p class="hint">Обновление произойдёт автоматически…</p>
  </div>
</main>
<script>
  (function () {
    function check() {
      fetch('/__maintenance', { cache: 'no-store' })
        .then(function (r) { return r.json(); })
        .then(function (d) { if (!d.maintenance) { location.reload(); } })
        .catch(function () {});
    }
    setInterval(check, 8000);
  })();
</script>
</body></html>
"""

# The cassette player runs as a separate server on the same device. It is
# exposed inside the messenger at /cassette/ so one tunnel covers both apps.
CASSETTE_UPSTREAM = os.environ.get("CASSETTE_UPSTREAM", "127.0.0.1:8765")
CASSETTE_PAGE = "/cassette/winamp_casse_player.html"

SESSION_COOKIE = "svyaz_session"
SESSION_TTL = 30 * 86400
ONLINE_TTL = 75.0
TYPING_TTL = 6.0
MAX_JSON = 1_000_000
MAX_UPLOAD = 50 * 1024 * 1024
LIMITS = {"username": 24, "display": 40, "status": 80, "room": 60, "message": 4000}
STATUSES = {"online", "away", "dnd", "invisible"}
AVATAR_COLORS = [
    "#2787f5", "#7bd500", "#ffa726", "#e64646",
    "#9c27b0", "#00bcd4", "#795548", "#3f51b5",
]
ROOM_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    password_salt TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    avatar TEXT,
    avatar_color TEXT NOT NULL DEFAULT '#2787f5',
    status TEXT NOT NULL DEFAULT 'online',
    status_text TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL DEFAULT 'user',
    last_seen REAL NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS chats (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (kind IN ('dm', 'room')),
    title TEXT,
    code TEXT UNIQUE,
    owner_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS chat_members (
    chat_id INTEGER NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    role TEXT NOT NULL DEFAULT 'member',
    joined_at REAL NOT NULL,
    last_read_id INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (chat_id, user_id)
);

CREATE TABLE IF NOT EXISTS files (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    name TEXT NOT NULL,
    stored TEXT NOT NULL UNIQUE,
    size INTEGER NOT NULL,
    mime TEXT NOT NULL,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    kind TEXT NOT NULL DEFAULT 'text' CHECK (kind IN ('text', 'file', 'system')),
    body TEXT NOT NULL DEFAULT '',
    file_id INTEGER REFERENCES files(id) ON DELETE SET NULL,
    created_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_messages_chat ON messages(chat_id, id);
CREATE INDEX IF NOT EXISTS idx_messages_file ON messages(file_id);
CREATE INDEX IF NOT EXISTS idx_members_user ON chat_members(user_id);
CREATE INDEX IF NOT EXISTS idx_sessions_expiry ON sessions(expires_at);

CREATE TABLE IF NOT EXISTS wall_posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    body TEXT NOT NULL DEFAULT '',
    image TEXT,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS wall_comments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id INTEGER NOT NULL REFERENCES wall_posts(id) ON DELETE CASCADE,
    user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    anon_name TEXT,
    body TEXT NOT NULL,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS feed_posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL DEFAULT '',
    image TEXT,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS feed_comments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id INTEGER NOT NULL REFERENCES feed_posts(id) ON DELETE CASCADE,
    user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    anon_name TEXT,
    body TEXT NOT NULL,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS stars (
    post_id INTEGER NOT NULL REFERENCES feed_posts(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at REAL NOT NULL,
    PRIMARY KEY (post_id, user_id)
);

CREATE TABLE IF NOT EXISTS friendships (
    user_low INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    user_high INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    initiator_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','friends')),
    created_at REAL NOT NULL,
    PRIMARY KEY (user_low, user_high)
);

CREATE TABLE IF NOT EXISTS wall_likes (
    post_id INTEGER NOT NULL REFERENCES wall_posts(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at REAL NOT NULL,
    PRIMARY KEY (post_id, user_id)
);

CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    kind TEXT NOT NULL DEFAULT '',
    actor_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
    text TEXT NOT NULL DEFAULT '',
    link TEXT NOT NULL DEFAULT '',
    is_read INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS albums (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS photos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    album_id INTEGER REFERENCES albums(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS guestbook (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    name TEXT NOT NULL,
    homepage TEXT,
    body TEXT NOT NULL,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS publics (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slug TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    avatar TEXT,
    owner_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS public_members (
    public_id INTEGER NOT NULL REFERENCES publics(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    role TEXT NOT NULL DEFAULT 'member',
    joined_at REAL NOT NULL,
    PRIMARY KEY (public_id, user_id)
);

CREATE TABLE IF NOT EXISTS counters (
    name TEXT PRIMARY KEY,
    value INTEGER NOT NULL DEFAULT 0
);
"""

PUBLIC_SCHEMA = """
CREATE TABLE IF NOT EXISTS posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    author_id INTEGER,
    author_name TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL DEFAULT '',
    image TEXT,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS comments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id INTEGER NOT NULL,
    author_id INTEGER,
    author_name TEXT NOT NULL,
    body TEXT NOT NULL,
    is_anon INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS views (
    post_id INTEGER PRIMARY KEY,
    count INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS likes (
    post_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (post_id, user_id)
);
"""

_condition = threading.Condition()
_write_lock = threading.RLock()
_typing: dict[tuple[int, int], float] = {}
_login_failures: dict[str, list[float]] = {}

# Anti-bot flood guards (in-memory, reset on restart).
_reg_attempts_ip: dict[str, list[float]] = {}
_reg_attempts_all: list[float] = []
_send_log: dict[int, list[tuple[float, str]]] = {}
_flood_lock = threading.Lock()


def client_ip_of(handler) -> str:
    forwarded = (handler.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
    if forwarded:
        return forwarded[:64]
    return handler.client_address[0] if handler.client_address else "?"


def check_register_rate(ip: str) -> None:
    now_ts = now()
    with _flood_lock:
        mine = [ts for ts in _reg_attempts_ip.get(ip, []) if ts > now_ts - 600]
        _reg_attempts_ip[ip] = mine
        _reg_attempts_all[:] = [ts for ts in _reg_attempts_all if ts > now_ts - 600]
        if len(mine) >= 4 or len(_reg_attempts_all) >= 12:
            raise ApiError(429, "rate_limited", "Слишком много регистраций подряд — попробуй позже.")
        mine.append(now_ts)
        _reg_attempts_all.append(now_ts)


def check_send_rate(user, body: str) -> None:
    now_ts = now()
    uid = user["id"]
    age = now_ts - (user["created_at"] or now_ts)
    with _flood_lock:
        entries = [(ts, text) for ts, text in _send_log.get(uid, []) if ts > now_ts - 60]
        _send_log[uid] = entries
        if sum(1 for _, text in entries if text == body) >= 3:
            raise ApiError(429, "rate_limited", "Одинаковые сообщения подряд запрещены — передохни минуту.")
        if age < 600:
            if len(entries) >= 4:
                raise ApiError(429, "rate_limited", "Новый аккаунт: не больше 4 сообщений в минуту.")
        elif len(entries) >= 30 or sum(1 for ts, _ in entries if ts > now_ts - 10) >= 10:
            raise ApiError(429, "rate_limited", "Слишком быстро — подожди немного.")
        entries.append((now_ts, body))


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def now() -> float:
    return time.time()


# --------------------------------------------------------------------------
# Database helpers
# --------------------------------------------------------------------------
def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=20)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def query(sql: str, params: tuple = ()) -> list[sqlite3.Row]:
    conn = connect()
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def query_one(sql: str, params: tuple = ()) -> sqlite3.Row | None:
    rows = query(sql, params)
    return rows[0] if rows else None


def execute(sql: str, params: tuple = ()) -> int:
    with _write_lock:
        conn = connect()
        try:
            cur = conn.execute(sql, params)
            conn.commit()
            return cur.lastrowid
        finally:
            conn.close()


@contextmanager
def write_tx():
    with _write_lock:
        conn = connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def ensure_column(conn: sqlite3.Connection, table: str, column: str, ddl: str) -> None:
    cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")


def init_db() -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    UPLOADS.mkdir(parents=True, exist_ok=True)
    MEDIA.mkdir(parents=True, exist_ok=True)
    PUBLICS_DIR.mkdir(parents=True, exist_ok=True)
    # journal_mode cannot be changed inside a transaction, so set it first.
    raw = sqlite3.connect(DB_PATH)
    try:
        raw.execute("PRAGMA journal_mode = WAL")
    finally:
        raw.close()
    with write_tx() as conn:
        conn.executescript(SCHEMA)
        ensure_column(conn, "users", "role", "role TEXT NOT NULL DEFAULT 'user'")
        ensure_column(conn, "users", "avatar", "avatar TEXT")
        ensure_column(conn, "users", "birthday", "birthday TEXT NOT NULL DEFAULT ''")
        ensure_column(conn, "users", "city", "city TEXT NOT NULL DEFAULT ''")
        ensure_column(conn, "users", "about", "about TEXT NOT NULL DEFAULT ''")
        ensure_column(conn, "publics", "avatar", "avatar TEXT")
        # Existing publics predate members: give each owner a membership row.
        for row in conn.execute("SELECT id, owner_id FROM publics WHERE owner_id IS NOT NULL").fetchall():
            conn.execute(
                "INSERT OR IGNORE INTO public_members(public_id,user_id,role,joined_at) VALUES(?,?,'owner',?)",
                (row[0], row[1], now()),
            )
        ensure_column(conn, "messages", "edited_at", "edited_at REAL NOT NULL DEFAULT 0")
        ensure_column(conn, "messages", "deleted_at", "deleted_at REAL NOT NULL DEFAULT 0")
        # Wall posts used to be owned and authored by the same user. Profiles
        # now allow writing on someone else's wall, so the author is stored
        # separately from the wall owner.
        ensure_column(conn, "wall_posts", "author_id", "author_id INTEGER REFERENCES users(id) ON DELETE SET NULL")
        ensure_column(conn, "wall_posts", "repost_of", "repost_of INTEGER REFERENCES wall_posts(id) ON DELETE SET NULL")
        # promote first user to owner for bootstrap
        row = conn.execute("SELECT id FROM users ORDER BY id ASC LIMIT 1").fetchone()
        if row:
            conn.execute("UPDATE users SET role='owner' WHERE id=? AND (role IS NULL OR role='' OR role='user') AND NOT EXISTS (SELECT 1 FROM users WHERE role='owner')", (row[0],))
    prune_sessions()


def prune_sessions() -> None:
    execute("DELETE FROM sessions WHERE expires_at < ?", (now(),))


# --------------------------------------------------------------------------
# Users and sessions
# --------------------------------------------------------------------------
def _bound_salt(username: str, salt_hex: str) -> bytes:
    """Password salt bound to the login: the same password and the same
    stored salt still yield a different hash for a different username, so
    a copied salt+hash pair cannot be replayed under another account."""
    return (salt_hex + ":" + username.strip().lower()).encode("utf-8")


def hash_password(
    password: str, salt_hex: str | None = None, username: str | None = None
) -> tuple[str, str]:
    salt_hex = salt_hex or secrets.token_hex(16)
    if username:
        # v2 scheme: derivation includes the login; marker stored in salt.
        digest = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), _bound_salt(username, salt_hex), 180_000
        ).hex()
        return f"v2:{salt_hex}", digest
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), 180_000
    ).hex()
    return salt_hex, digest


def verify_password(
    password: str, salt_hex: str, expected: str, username: str | None = None
) -> bool:
    if salt_hex.startswith("v2:"):
        if not username:
            return False
        _, digest = hash_password(password, salt_hex[3:], username=username)
    else:
        _, digest = hash_password(password, salt_hex)
    return secrets.compare_digest(digest, expected)


def create_session(user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    execute(
        "INSERT INTO sessions(token, user_id, created_at, expires_at) VALUES(?,?,?,?)",
        (token, user_id, now(), now() + SESSION_TTL),
    )
    return token


def session_cookie(token: str, max_age: int = SESSION_TTL) -> str:
    return (
        f"{SESSION_COOKIE}={token}; Path=/; HttpOnly; SameSite=Lax; "
        f"Max-Age={max_age}"
    )


def touch_user(user_id: int, minimum_gap: float = 8.0) -> None:
    row = query_one("SELECT last_seen FROM users WHERE id=?", (user_id,))
    if row is None:
        return
    if now() - (row["last_seen"] or 0) >= minimum_gap:
        execute("UPDATE users SET last_seen=? WHERE id=?", (now(), user_id))


def effective_status(row: sqlite3.Row, viewer_id: int = 0) -> str:
    status = row["status"] or "online"
    if row["id"] == viewer_id:
        return status
    if status == "invisible" or now() - (row["last_seen"] or 0) > ONLINE_TTL:
        return "offline"
    return status


def role_of(row) -> str:
    try:
        role = (row["role"] or "user").strip().lower()
    except Exception:
        role = "user"
    return role if role in ("user", "moderator", "admin", "owner") else "user"


def is_staff(row) -> bool:
    return role_of(row) in ("moderator", "admin", "owner")


def can_manage_roles(row) -> bool:
    return role_of(row) in ("admin", "owner")


def role_label(role: str) -> str:
    return {"owner": "владелец", "admin": "админ", "moderator": "модератор", "user": "юзер"}.get(role, role)


def public_user(row: sqlite3.Row, viewer_id: int = 0) -> dict:
    status = effective_status(row, viewer_id)
    role = role_of(row)
    return {
        "id": row["id"],
        "username": row["username"],
        "displayName": row["display_name"],
        "avatar": row["avatar"] or "",
        "avatarColor": row["avatar_color"] or AVATAR_COLORS[0],
        "status": status,
        "statusText": row["status_text"] or "",
        "role": role,
        "roleLabel": role_label(role),
        "online": status != "offline",
        "lastSeen": row["last_seen"] or 0,
    }


def own_user(row: sqlite3.Row) -> dict:
    data = public_user(row, row["id"])
    data["chosenStatus"] = row["status"]
    data["me"] = True
    data["canModerate"] = is_staff(row)
    data["canManageRoles"] = can_manage_roles(row)
    return data


# --------------------------------------------------------------------------
# Chats and messages
# --------------------------------------------------------------------------
def member_rows(chat_id: int) -> list[sqlite3.Row]:
    return query(
        """
        SELECT u.*, m.role, m.last_read_id, m.joined_at
        FROM chat_members m JOIN users u ON u.id = m.user_id
        WHERE m.chat_id=? ORDER BY m.joined_at
        """,
        (chat_id,),
    )


def membership(chat_id: int, user_id: int) -> sqlite3.Row | None:
    return query_one(
        "SELECT * FROM chat_members WHERE chat_id=? AND user_id=?",
        (chat_id, user_id),
    )


def require_member(chat_id: int, user_id: int) -> sqlite3.Row:
    chat = query_one("SELECT * FROM chats WHERE id=?", (chat_id,))
    if chat is None:
        raise ApiError(404, "chat_not_found", "Чат не найден")
    if membership(chat_id, user_id) is None:
        raise ApiError(403, "not_member", "Вы не участник этого чата")
    return chat


def member_chats(user_id: int) -> list[sqlite3.Row]:
    return query(
        """
        SELECT c.*, m.last_read_id, m.role
        FROM chats c JOIN chat_members m ON m.chat_id = c.id
        WHERE m.user_id=? ORDER BY c.id DESC
        """,
        (user_id,),
    )


def last_message_row(chat_id: int) -> sqlite3.Row | None:
    return query_one(
        """
        SELECT msg.*, u.display_name, u.username, u.avatar_color,
               f.name AS file_name
        FROM messages msg
        JOIN users u ON u.id = msg.user_id
        LEFT JOIN files f ON f.id = msg.file_id
        WHERE msg.chat_id=? ORDER BY msg.id DESC LIMIT 1
        """,
        (chat_id,),
    )


def message_brief(row: sqlite3.Row | None) -> dict | None:
    if not row:
        return None
    if row["kind"] == "file":
        preview = f"Файл: {row['file_name'] or 'вложение'}"
    else:
        preview = row["body"] or ""
    return {
        "id": row["id"],
        "kind": row["kind"],
        "preview": preview[:90],
        "createdAt": row["created_at"],
        "userId": row["user_id"],
        "authorName": row["display_name"],
    }


def chat_summary(chat: sqlite3.Row, viewer_id: int) -> dict:
    members = member_rows(chat["id"])
    viewer = next((m for m in members if m["id"] == viewer_id), None)
    last_read = viewer["last_read_id"] if viewer else 0
    last = last_message_row(chat["id"])
    unread = query_one(
        "SELECT COUNT(*) AS n FROM messages WHERE chat_id=? AND id>? AND user_id<>? AND kind<>'system'",
        (chat["id"], last_read, viewer_id),
    )["n"]

    peer = None
    if chat["kind"] == "dm":
        peer = next((m for m in members if m["id"] != viewer_id), None)
        title = peer["display_name"] if peer else "Диалог"
    else:
        title = chat["title"] or "Комната"

    online = sum(1 for m in members if effective_status(m, viewer_id) != "offline")
    return {
        "id": chat["id"],
        "kind": chat["kind"],
        "title": title,
        "code": chat["code"] if chat["kind"] == "room" else None,
        "ownerId": chat["owner_id"],
        "myRole": viewer["role"] if viewer else None,
        "members": [public_user(m, viewer_id) for m in members],
        "memberCount": len(members),
        "onlineCount": online,
        "peer": public_user(peer, viewer_id) if peer else None,
        "lastReadId": last_read,
        "unread": unread,
        "lastMessage": message_brief(last),
        "createdAt": chat["created_at"],
    }


def chats_payload(user_id: int) -> list[dict]:
    return [chat_summary(chat, user_id) for chat in member_chats(user_id)]


MSG_SELECT = """
            SELECT msg.*, u.display_name, u.username, u.avatar, u.avatar_color, u.role AS user_role,
                   f.name AS file_name, f.mime AS file_mime, f.size AS file_size
            FROM messages msg JOIN users u ON u.id = msg.user_id
            LEFT JOIN files f ON f.id = msg.file_id
"""

def message_rows(chat_id: int, after: int = 0, before: int = 0, limit: int = 60) -> list[sqlite3.Row]:
    if after:
        return query(
            MSG_SELECT + " WHERE msg.chat_id=? AND msg.id>? ORDER BY msg.id ASC LIMIT ?",
            (chat_id, after, limit),
        )
    if before:
        rows = query(
            MSG_SELECT + " WHERE msg.chat_id=? AND msg.id<? ORDER BY msg.id DESC LIMIT ?",
            (chat_id, before, limit),
        )
        return list(reversed(rows))
    rows = query(
        MSG_SELECT + " WHERE msg.chat_id=? ORDER BY msg.id DESC LIMIT ?",
        (chat_id, limit),
    )
    return list(reversed(rows))


def public_message(row: sqlite3.Row, members: list[sqlite3.Row], viewer_id: int) -> dict:
    read_by = [
        m["display_name"]
        for m in members
        if m["id"] != row["user_id"] and (m["last_read_id"] or 0) >= row["id"]
    ]
    file_data = None
    if row["file_id"] and not row["deleted_at"] :
        file_data = {
            "id": row["file_id"],
            "name": row["file_name"],
            "mime": row["file_mime"],
            "size": row["file_size"],
        }
    deleted = bool(row["deleted_at"])
    body = "" if deleted else (row["body"] or "")
    return {
        "id": row["id"],
        "chatId": row["chat_id"],
        "userId": row["user_id"],
        "author": {
            "id": row["user_id"],
            "displayName": row["display_name"],
            "username": row["username"],
            "avatar": row["avatar"] or "",
            "avatarColor": row["avatar_color"],
        },
        "kind": row["kind"],
        "body": body,
        "file": file_data,
        "createdAt": row["created_at"],
        "editedAt": row["edited_at"] or 0,
        "deleted": deleted,
        "readBy": len(read_by),
        "readByNames": read_by[:3],
        "read": bool(read_by) if viewer_id == row["user_id"] else False,
    }


def messages_payload(chat_id: int, viewer_id: int, rows: list[sqlite3.Row]) -> list[dict]:
    members = member_rows(chat_id)
    return [public_message(row, members, viewer_id) for row in rows]


def insert_message(chat_id: int, user_id: int, kind: str, body: str = "", file_id: int | None = None) -> int:
    message_id = execute(
        "INSERT INTO messages(chat_id, user_id, kind, body, file_id, created_at) VALUES(?,?,?,?,?,?)",
        (chat_id, user_id, kind, body, file_id, now()),
    )
    with _condition:
        _condition.notify_all()
    return message_id


def ensure_dm(user_a: int, user_b: int) -> int:
    with write_tx() as conn:
        row = conn.execute(
            """
            SELECT c.id FROM chats c
            JOIN chat_members m1 ON m1.chat_id=c.id AND m1.user_id=?
            JOIN chat_members m2 ON m2.chat_id=c.id AND m2.user_id=?
            WHERE c.kind='dm'
              AND (SELECT COUNT(*) FROM chat_members m WHERE m.chat_id=c.id)=2
            LIMIT 1
            """,
            (user_a, user_b),
        ).fetchone()
        if row:
            return row["id"]
        cur = conn.execute(
            "INSERT INTO chats(kind, title, code, owner_id, created_at) VALUES('dm', NULL, NULL, ?, ?)",
            (user_a, now()),
        )
        chat_id = cur.lastrowid
        conn.executemany(
            "INSERT INTO chat_members(chat_id, user_id, role, joined_at) VALUES(?,?,?,?)",
            [(chat_id, user_a, "owner", now()), (chat_id, user_b, "member", now())],
        )
        return chat_id


def new_room_code() -> str:
    for _ in range(60):
        code = "".join(secrets.choice(ROOM_ALPHABET) for _ in range(6))
        if query_one("SELECT 1 FROM chats WHERE code=?", (code,)) is None:
            return code
    raise ApiError(500, "code_error", "Не удалось создать код комнаты")


def ensure_lobby() -> None:
    with write_tx() as conn:
        row = conn.execute("SELECT id FROM chats WHERE code='LOBBY'").fetchone()
        if row is None:
            conn.execute(
                "INSERT INTO chats(kind, title, code, owner_id, created_at) VALUES('room', ?, 'LOBBY', NULL, ?)",
                ("Общий чат", now()),
            )


# --------------------------------------------------------------------------
# Watchbot: an invisible presence bot. It never posts and never appears in
# user lists (status "invisible" reads as offline to everyone else, and
# /api/users filters it out); it only keeps last_seen fresh so the server
# always has a heartbeat user. Disable with GOVORILKA_BOT=0.
# --------------------------------------------------------------------------
BOT_USERNAME = os.environ.get("GOVORILKA_BOT_NAME", "watchbot")


def ensure_watchbot() -> None:
    row = query_one("SELECT id FROM users WHERE username=?", (BOT_USERNAME,))
    if row is None:
        salt, digest = hash_password(secrets.token_urlsafe(32), username=BOT_USERNAME)
        execute(
            "INSERT INTO users(username, display_name, password_salt, password_hash, "
            "avatar_color, status, status_text, role, last_seen, created_at) "
            "VALUES(?,?,?,?,?,'invisible','','user',?,?)",
            (BOT_USERNAME, BOT_USERNAME, salt, digest, "#555555", now(), now()),
        )
    else:
        execute(
            "UPDATE users SET status='invisible', status_text='' WHERE username=?",
            (BOT_USERNAME,),
        )


def _watchbot_loop() -> None:
    while True:
        try:
            if not is_maintenance():
                execute(
                    "UPDATE users SET status='invisible', status_text='', last_seen=? WHERE username=?",
                    (now(), BOT_USERNAME),
                )
        except Exception:
            pass
        time.sleep(45)


# Railway Free (serverless) sleeps after 5-10 minutes without OUTBOUND
# traffic. A tiny periodic outbound request keeps the container awake; the
# public Worker ping is a harmless endpoint for this. Enabled automatically
# when Railway injects its environment variables, or explicitly via
# GOVORILKA_KEEPALIVE_URL; set it to "off" to disable.
KEEPALIVE_URL = os.environ.get("GOVORILKA_KEEPALIVE_URL", "").strip()
if not KEEPALIVE_URL and os.environ.get("RAILWAY_ENVIRONMENT"):
    KEEPALIVE_URL = "https://boltalka-tunnel.kegor9440.workers.dev/__tunnel/ping"
if KEEPALIVE_URL.lower() in {"off", "0", "none", "false"}:
    KEEPALIVE_URL = ""
KEEPALIVE_INTERVAL = max(60, int(os.environ.get("GOVORILKA_KEEPALIVE_INTERVAL", "240") or 240))


def _keepalive_loop() -> None:
    while True:
        time.sleep(KEEPALIVE_INTERVAL)
        try:
            req = urllib.request.Request(
                KEEPALIVE_URL,
                headers={"User-Agent": "Govorilka2003-keepalive/1.0"},
            )
            with urllib.request.urlopen(req, timeout=20) as resp:
                resp.read(64)
        except Exception:
            pass


def join_lobby(user_id: int) -> int:
    ensure_lobby()
    lobby = query_one("SELECT * FROM chats WHERE code='LOBBY'")
    if lobby is None:
        raise ApiError(500, "lobby_error", "Общий чат недоступен")
    execute(
        "INSERT OR IGNORE INTO chat_members(chat_id, user_id, role, joined_at) VALUES(?,?,?,?)",
        (lobby["id"], user_id, "member", now()),
    )
    return lobby["id"]


def typing_names(chat_id: int, viewer_id: int) -> list[str]:
    cutoff = now() - TYPING_TTL
    with _lock_typing():
        stale = [key for key, ts in _typing.items() if ts < cutoff]
        for key in stale:
            _typing.pop(key, None)
        user_ids = {
            uid for (cid, uid), ts in _typing.items()
            if cid == chat_id and uid != viewer_id and ts >= cutoff
        }
    if not user_ids:
        return []
    placeholders = ",".join("?" for _ in user_ids)
    rows = query(
        f"SELECT display_name FROM users WHERE id IN ({placeholders}) ORDER BY display_name",
        tuple(user_ids),
    )
    return [row["display_name"] for row in rows]


def _lock_typing():
    return _write_lock


def clean_text(value, limit: int) -> str:
    text = str(value or "").replace("\r\n", "\n").strip()
    text = "".join(ch for ch in text if ch in "\n\t" or ord(ch) >= 32)
    return text[:limit]


def clean_username(value) -> str:
    return str(value or "").strip().lower()


def clean_display(value, fallback: str = "") -> str:
    text = clean_text(value, LIMITS["display"]).replace("\n", " ").strip()
    return text or fallback


def avatar_for(seed: str) -> str:
    return AVATAR_COLORS[sum(ord(ch) for ch in seed) % len(AVATAR_COLORS)]


# --------------------------------------------------------------------------
# Retro extras: media, counter, wall, feed, publics, guestbook
# --------------------------------------------------------------------------
MEDIA_RE = re.compile(r"^[a-f0-9]{20}\.(?:jpg|jpeg|png|gif|webp)$")

TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh",
    "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o",
    "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "h", "ц": "c",
    "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu",
    "я": "ya",
}


def slugify(text) -> str:
    chars = []
    for ch in str(text or "").lower():
        if ch in TRANSLIT:
            chars.append(TRANSLIT[ch])
        elif ch.isascii() and ch.isalnum():
            chars.append(ch)
        elif ch in " -_/":
            chars.append("-")
    slug = re.sub(r"-+", "-", "".join(chars)).strip("-")[:40]
    return slug or "public"


_static_cache: dict[str, tuple[int, int, bytes, bytes, str]] = {}
_static_cache_lock = threading.Lock()


def cached_static(path: Path) -> tuple[bytes, bytes, str]:
    """Raw bytes, gzip bytes and ETag for a static file, cached by mtime."""
    stat = path.stat()
    key = str(path)
    with _static_cache_lock:
        hit = _static_cache.get(key)
    if hit and hit[0] == stat.st_mtime_ns and hit[1] == stat.st_size:
        return hit[2], hit[3], hit[4]
    data = path.read_bytes()
    packed = gzip.compress(data, 6) if len(data) >= 1024 else b""
    etag = f'"{stat.st_mtime_ns:x}-{stat.st_size:x}"'
    with _static_cache_lock:
        _static_cache[key] = (stat.st_mtime_ns, stat.st_size, data, packed, etag)
    return data, packed, etag


def media_path(name: str) -> Path:
    if not MEDIA_RE.fullmatch(name or ""):
        raise ApiError(404, "media_not_found", "Картинка не найдена")
    path = MEDIA / name
    if not path.is_file():
        raise ApiError(404, "media_not_found", "Картинка не найдена")
    return path


def bump_counter(name: str, amount: int = 1) -> int:
    with write_tx() as conn:
        conn.execute(
            "INSERT INTO counters(name, value) VALUES(?, ?) "
            "ON CONFLICT(name) DO UPDATE SET value = value + ?",
            (name, amount, amount),
        )
        return conn.execute("SELECT value FROM counters WHERE name=?", (name,)).fetchone()["value"]


@contextmanager
def public_db(slug: str, create: bool = False):
    if not re.fullmatch(r"[a-z0-9-]{2,60}", slug or ""):
        raise ApiError(400, "bad_public", "Неверный адрес паблика")
    path = PUBLICS_DIR / f"{slug}.db"
    if not create and not path.is_file():
        raise ApiError(404, "public_not_found", "Паблик не найден")
    PUBLICS_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=20)
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(PUBLIC_SCHEMA)
        # Older public databases get the VK-style fields lazily.
        post_cols = {r[1] for r in conn.execute("PRAGMA table_info(posts)")}
        if "pinned" not in post_cols:
            conn.execute("ALTER TABLE posts ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0")
        comment_cols = {r[1] for r in conn.execute("PRAGMA table_info(comments)")}
        if "author_id" not in comment_cols:
            conn.execute("ALTER TABLE comments ADD COLUMN author_id INTEGER")
        yield conn
        conn.commit()
    finally:
        conn.close()


def create_public(title: str, description: str, owner_id: int | None) -> sqlite3.Row:
    base = slugify(title)
    slug = base
    number = 2
    while query_one("SELECT 1 FROM publics WHERE slug=?", (slug,)):
        slug = f"{base}-{number}"
        number += 1
    execute(
        "INSERT INTO publics(slug, title, description, owner_id, created_at) VALUES(?,?,?,?,?)",
        (slug, title, description, owner_id, now()),
    )
    created = query_one("SELECT * FROM publics WHERE slug=?", (slug,))
    if owner_id:
        execute(
            "INSERT OR IGNORE INTO public_members(public_id,user_id,role,joined_at) VALUES(?,?,'owner',?)",
            (created["id"], owner_id, now()),
        )
    owner = query_one("SELECT display_name FROM users WHERE id=?", (owner_id,)) if owner_id else None
    author_name = owner["display_name"] if owner else "SYSOP"
    with public_db(slug, create=True) as conn:
        cur = conn.execute(
            "INSERT INTO posts(author_id, author_name, title, body, created_at) "
            "VALUES(?,?,'ДОБРО ПОЖАЛОВАТЬ',?,?)",
            (
                owner_id,
                author_name,
                f"Это автономный мини-сайт паблика «{title}». Подписывайтесь, пишите записи, "
                "ставьте сердечки и комментируйте. У паблика своя база данных.",
                now(),
            ),
        )
        conn.execute("INSERT OR IGNORE INTO views(post_id, count) VALUES(?, 0)", (cur.lastrowid,))
    return created


PUBLIC_ROLE_LABEL = {"owner": "владелец", "admin": "админ", "moderator": "модератор", "member": "участник"}
PUBLIC_ROLE_RANK = {"owner": 0, "admin": 1, "moderator": 2, "member": 3}


def public_row(slug: str) -> sqlite3.Row:
    row = query_one(
        "SELECT p.*, u.display_name AS owner_name FROM publics p LEFT JOIN users u ON u.id=p.owner_id WHERE p.slug=?",
        (slug,),
    )
    if row is None:
        raise ApiError(404, "public_not_found", "Паблик не найден")
    return row


def public_role(public_id: int, user_id: int) -> str | None:
    row = query_one(
        "SELECT role FROM public_members WHERE public_id=? AND user_id=?", (public_id, user_id)
    )
    return row["role"] if row else None


def public_member_count(public_id: int) -> int:
    return query_one("SELECT COUNT(*) AS n FROM public_members WHERE public_id=?", (public_id,))["n"]


def public_members_json(public_id: int, limit: int = 40) -> list[dict]:
    rows = query(
        """
        SELECT u.*, m.role AS member_role, m.joined_at AS member_joined
        FROM public_members m JOIN users u ON u.id=m.user_id
        WHERE m.public_id=?
        ORDER BY CASE m.role WHEN 'owner' THEN 0 WHEN 'admin' THEN 1 WHEN 'moderator' THEN 2 ELSE 3 END,
                 m.joined_at ASC
        LIMIT ?
        """,
        (public_id, limit),
    )
    return [
        public_user(row) | {
            "publicRole": row["member_role"],
            "publicRoleLabel": PUBLIC_ROLE_LABEL.get(row["member_role"], row["member_role"]),
            "joinedAt": row["member_joined"],
        }
        for row in rows
    ]


def public_permissions(role: str | None) -> dict:
    return {
        "canPost": role is not None,
        "canPin": role in ("owner", "admin", "moderator"),
        "canModerate": role in ("owner", "admin", "moderator"),
        "canEdit": role in ("owner", "admin"),
        "canManageRoles": role in ("owner", "admin"),
    }


def users_by_ids(ids) -> dict[int, sqlite3.Row]:
    wanted = {int(i) for i in ids if i}
    if not wanted:
        return {}
    marks = ",".join("?" for _ in wanted)
    return {row["id"]: row for row in query(f"SELECT * FROM users WHERE id IN ({marks})", tuple(wanted))}


def require_public_role(public_id: int, user_id: int, allowed: tuple[str, ...]) -> str:
    role = public_role(public_id, user_id)
    if role not in allowed:
        raise ApiError(403, "forbidden", "Недостаточно прав в этом паблике")
    return role


SEED_PUBLICS = [
    ("Анонимные мемы", "Смешно, пока не объяснять. Картинки, комментарии и странные мысли."),
    ("Кассетный склад", "Плёнка, вкладыши и морфий для ушей. Музыка, которая ещё шумит."),
    ("Чёрный рынок", "Куплю, продам, обменяю. Торг уместен. Обман — на свой страх."),
    ("Кино 2003", "Пиратские DVD, видеосалон и отзывы без спойлеров."),
]


def seed_publics() -> None:
    if query_one("SELECT 1 FROM publics"):
        return
    for title, description in SEED_PUBLICS:
        create_public(title, description, None)


def seed_guestbook() -> None:
    if query_one("SELECT 1 FROM guestbook"):
        return
    entries = [
        ("webmaster", "http://svyaz.local", "Первый! Сайт живой, не ломайте. ICQ 1337."),
        ("Гость из 2003", "http://www.example.com", "Нашёл вас через кольцо сайтов. У вас тут уютно и странно. Добавьте меня в аську!"),
    ]
    for name, homepage, body in entries:
        execute(
            "INSERT INTO guestbook(user_id, name, homepage, body, created_at) VALUES(NULL,?,?,?,?)",
            (name, homepage, body, now()),
        )


def seed_counter() -> None:
    with write_tx() as conn:
        conn.execute("INSERT OR IGNORE INTO counters(name, value) VALUES('visits', 133336)")


def friendship_pair(a_id: int, b_id: int) -> tuple[int, int]:
    return (min(a_id, b_id), max(a_id, b_id))


def friendship_between(a_id: int, b_id: int):
    low, high = friendship_pair(a_id, b_id)
    return query_one(
        "SELECT * FROM friendships WHERE user_low=? AND user_high=?", (low, high)
    )


def friendship_status(viewer_id: int, other_id: int) -> str:
    if viewer_id == other_id:
        return "self"
    row = friendship_between(viewer_id, other_id)
    if row is None:
        return "none"
    if row["status"] == "friends":
        return "friends"
    return "outgoing" if row["initiator_id"] == viewer_id else "incoming"


def friend_ids(user_id: int) -> list[int]:
    rows = query(
        "SELECT user_low, user_high FROM friendships WHERE status='friends' AND (user_low=? OR user_high=?)",
        (user_id, user_id),
    )
    return [r["user_high"] if r["user_low"] == user_id else r["user_low"] for r in rows]


def notify(recipient_id, kind, actor, text, link) -> None:
    if not recipient_id or (actor and recipient_id == actor["id"]):
        return
    execute(
        "INSERT INTO notifications(user_id,kind,actor_id,text,link,is_read,created_at) "
        "VALUES(?,?,?,?,?,0,?)",
        (recipient_id, kind, actor["id"] if actor else None, text, link, now()),
    )


def wall_post_json(row: sqlite3.Row, viewer_id: int = 0) -> dict:
    comments = query(
        """
        SELECT c.*, u.display_name AS user_name, u.username AS user_username
        FROM wall_comments c LEFT JOIN users u ON u.id = c.user_id
        WHERE c.post_id=? ORDER BY c.id
        """,
        (row["id"],),
    )
    repost_of = row["repost_of"] if "repost_of" in row.keys() else None
    repost_from = None
    if repost_of:
        original = query_one(
            "SELECT u.username FROM wall_posts w JOIN users u ON u.id=COALESCE(w.author_id, w.user_id) WHERE w.id=?",
            (repost_of,),
        )
        repost_from = original["username"] if original else None
    like_count = query_one(
        "SELECT COUNT(*) AS n FROM wall_likes WHERE post_id=?", (row["id"],)
    )["n"]
    liked = bool(
        viewer_id
        and query_one(
            "SELECT 1 FROM wall_likes WHERE post_id=? AND user_id=?", (row["id"], viewer_id)
        )
    )
    return {
        "id": row["id"],
        "body": row["body"],
        "image": row["image"],
        "createdAt": row["created_at"],
        "likes": like_count,
        "liked": liked,
        "ownerUsername": row["owner_username"] if "owner_username" in row.keys() else None,
        "repostOf": repost_of,
        "repostFrom": repost_from,
        "author": {
            "displayName": row["author_name"],
            "username": row["author_username"],
            "avatar": row["author_avatar"] or "",
            "avatarColor": row["author_color"],
            "status": row["author_status"],
        },
        "comments": [
            {
                "id": c["id"],
                "name": c["user_name"] or c["anon_name"] or "Аноним",
                "username": c["user_username"],
                "body": c["body"],
                "createdAt": c["created_at"],
                "anon": c["user_id"] is None,
            }
            for c in comments
        ],
    }


def feed_post_json(row: sqlite3.Row, viewer_id: int) -> dict:
    comments = query(
        """
        SELECT c.*, u.display_name AS user_name, u.username AS user_username
        FROM feed_comments c LEFT JOIN users u ON u.id = c.user_id
        WHERE c.post_id=? ORDER BY c.id
        """,
        (row["id"],),
    )
    starred = query_one(
        "SELECT 1 FROM stars WHERE post_id=? AND user_id=?", (row["id"], viewer_id)
    ) is not None
    return {
        "id": row["id"],
        "title": row["title"],
        "body": row["body"],
        "image": row["image"],
        "createdAt": row["created_at"],
        "author": {
            "displayName": row["author_name"],
            "username": row["author_username"],
            "avatar": row["author_avatar"] or "",
            "avatarColor": row["author_color"],
            "status": row["author_status"],
        },
        "stars": row["star_count"],
        "starred": starred,
        "comments": [
            {
                "id": c["id"],
                "name": c["user_name"] or c["anon_name"] or "Аноним",
                "username": c["user_username"],
                "body": c["body"],
                "createdAt": c["created_at"],
                "anon": c["user_id"] is None,
            }
            for c in comments
        ],
    }


def validate_image(value) -> str | None:
    if value in (None, ""):
        return None
    name = str(value)
    if not MEDIA_RE.fullmatch(name):
        raise ApiError(400, "bad_image", "Неверная картинка")
    return name


def homepage_url(value) -> str | None:
    url = clean_text(value, 200)
    if not url:
        return None
    if not re.match(r"^https?://", url, re.IGNORECASE):
        url = "http://" + url
    return url


# --------------------------------------------------------------------------
# Music (YouTube via yt-dlp, Discord-bot style: the server resolves and
# proxies the audio stream, the browser only talks to us)
# --------------------------------------------------------------------------
YTDLP_DIR = ROOT / "tools" / "yt_dlp_pkg"
_music_lock = threading.Lock()
_music_search_cache: dict[str, tuple[float, list[dict]]] = {}
_music_stream_cache: dict[str, tuple[float, str, dict]] = {}
MUSIC_SEARCH_TTL = 300
MUSIC_STREAM_TTL = 2700


def ytdlp_available() -> bool:
    if str(YTDLP_DIR) not in sys.path:
        sys.path.insert(0, str(YTDLP_DIR))
    try:
        import yt_dlp  # noqa: F401
        return True
    except Exception:
        return False


def _ytdlp():
    if str(YTDLP_DIR) not in sys.path:
        sys.path.insert(0, str(YTDLP_DIR))
    import yt_dlp
    return yt_dlp


def music_search(term: str, limit: int = 20) -> list[dict]:
    term = term.strip()[:120]
    if not term:
        return []
    key = term.lower()
    with _music_lock:
        cached = _music_search_cache.get(key)
        if cached and time.time() - cached[0] < MUSIC_SEARCH_TTL:
            return cached[1][:limit]
    yt_dlp = _ytdlp()
    opts = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": "in_playlist",
        "skip_download": True,
        "noplaylist": True,
        "socket_timeout": 20,
    }
    results: list[dict] = []
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(f"ytsearch{limit}:{term}", download=False)
    for entry in (info or {}).get("entries") or []:
        if not entry or not entry.get("id"):
            continue
        vid = str(entry["id"])
        results.append({
            "id": vid,
            "title": entry.get("title") or vid,
            "artist": entry.get("channel") or entry.get("uploader") or "YouTube",
            "duration": int(entry.get("duration") or 0),
            "thumb": f"/api/music/thumb/{vid}",
        })
    with _music_lock:
        _music_search_cache[key] = (time.time(), results)
        if len(_music_search_cache) > 80:
            oldest = sorted(_music_search_cache.items(), key=lambda kv: kv[1][0])[:20]
            for k, _ in oldest:
                _music_search_cache.pop(k, None)
    return results[:limit]


def music_resolve(video_id: str) -> tuple[str, dict]:
    """Return (direct_audio_url, meta) for a YouTube video id, cached."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{6,20}", video_id or ""):
        raise ApiError(400, "bad_video", "Неверный id трека")
    with _music_lock:
        cached = _music_stream_cache.get(video_id)
        if cached and time.time() - cached[0] < MUSIC_STREAM_TTL:
            return cached[1], cached[2]
    yt_dlp = _ytdlp()
    opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "socket_timeout": 20,
        "format": "bestaudio[ext=m4a]/bestaudio/best",
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=False)
    if not info:
        raise ApiError(502, "music_unavailable", "Не удалось получить трек")
    url = info.get("url")
    if not url:
        formats = [f for f in info.get("formats") or [] if f.get("acodec") not in (None, "none")]
        formats.sort(key=lambda f: f.get("abr") or f.get("tbr") or 0, reverse=True)
        if formats:
            url = formats[0].get("url")
    if not url:
        raise ApiError(502, "music_unavailable", "Нет аудиоформата для этого трека")
    meta = {
        "id": video_id,
        "title": info.get("title") or video_id,
        "artist": info.get("channel") or info.get("uploader") or "YouTube",
        "duration": int(info.get("duration") or 0),
        "thumb": f"/api/music/thumb/{video_id}",
    }
    with _music_lock:
        _music_stream_cache[video_id] = (time.time(), url, meta)
    return url, meta


MUSIC_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"


# --------------------------------------------------------------------------
# HTTP handler
# --------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = "Svyaz/1.0"
    protocol_version = "HTTP/1.1"

    # -- plumbing ----------------------------------------------------------
    def log_message(self, fmt, *args):
        if os.environ.get("MESSENGER_LOG"):
            super().log_message(fmt, *args)

    def do_GET(self):
        self.dispatch("GET")

    def do_HEAD(self):
        self.dispatch("HEAD")

    def do_POST(self):
        self.dispatch("POST")

    def do_DELETE(self):
        self.dispatch("DELETE")

    def do_PATCH(self):
        self.dispatch("PATCH")

    def dispatch(self, method: str):
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        qs = {key: values[-1] for key, values in parse_qs(parsed.query).items()}
        # A Handler instance handles several keep-alive requests in a row, so
        # per-request state must be reset every time.
        self._raw_body = None
        try:
            has_body = int(self.headers.get("Content-Length") or 0) > 0
        except ValueError:
            has_body = False
        self._body_pending = method in ("POST", "PUT", "PATCH") and has_body
        if path == "/__maintenance":
            return self.send_json({"ok": True, "maintenance": is_maintenance()})
        if is_maintenance():
            if path.startswith("/api/") or method not in ("GET", "HEAD"):
                return self.send_error_json(
                    503, "maintenance", "Технические шоколадки: сервер обновляется"
                )
            return self.serve_maintenance(head=(method == "HEAD"))
        if path.startswith("/media/") and method in ("GET", "HEAD"):
            return self.serve_media(path[len("/media/"):], head=(method == "HEAD"))
        if path in ("/cassette", "/cassette/"):
            self.send_response(302)
            self.send_header("Location", CASSETTE_PAGE)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        # /api/player/* -> cassette player API (used by Boltalka music tab)
        if path == "/api/player" or path.startswith("/api/player/"):
            upstream = "/api/" + path[len("/api/player/"):].lstrip("/")
            return self.proxy_player_api(method, upstream, parsed, head=(method == "HEAD"))
        if path.startswith("/cassette/"):
            return self.proxy_cassette(method, path, parsed.query, head=(method == "HEAD"))
        if path.startswith("/api/"):
            return self.handle_api(method, path, qs)
        if method in ("GET", "HEAD"):
            return self.serve_static(path, head=(method == "HEAD"))
        return self.send_json({"ok": False, "error": "method_not_allowed"}, 405)

    def send_json(self, payload: dict, status: int = 200, cookie: str | None = None):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        # Never leave an unread request body on a keep-alive connection.
        if getattr(self, "_body_pending", False):
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        if self.command == "HEAD":
            return
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def send_error_json(self, status: int, code: str, message: str):
        return self.send_json({"ok": False, "error": code, "message": message}, status)

    def read_body(self, limit: int = MAX_JSON) -> bytes:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ApiError(400, "bad_length", "Неверная длина запроса")
        if length < 0 or length > limit:
            raise ApiError(413, "too_large", "Запрос слишком большой")
        data = self.rfile.read(length) if length else b""
        self._body_pending = False
        return data

    def read_json(self) -> dict:
        raw = self._raw_body
        if raw is None:
            raw = self.read_body()
        try:
            value = json.loads(raw.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ApiError(400, "bad_json", "Некорректный JSON")
        if not isinstance(value, dict):
            raise ApiError(400, "bad_json", "Ожидался объект JSON")
        return value

    def cookie_token(self) -> str | None:
        header = self.headers.get("Cookie") or ""
        try:
            cookies = SimpleCookie(header)
        except Exception:
            return None
        morsel = cookies.get(SESSION_COOKIE)
        return morsel.value if morsel else None

    def current_user(self) -> sqlite3.Row | None:
        token = self.cookie_token()
        if not token:
            return None
        row = query_one(
            """
            SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id
            WHERE s.token=? AND s.expires_at>?
            """,
            (token, now()),
        )
        if row is None:
            return None
        touch_user(row["id"])
        return row

    # -- maintenance window --------------------------------------------------
    def serve_maintenance(self, head: bool = False):
        body = MAINTENANCE_PAGE.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if not head:
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    # -- static files ------------------------------------------------------
    def serve_static(self, path: str, head: bool = False):
        if path in ("", "/"):
            path = "/index.html"
        target = (WEB / path.lstrip("/")).resolve()
        try:
            target.relative_to(WEB.resolve())
        except ValueError:
            return self.send_error_json(404, "not_found", "Файл не найден")
        if not target.is_file():
            return self.send_error_json(404, "not_found", "Файл не найден")
        data, packed, etag = cached_static(target)
        if self.headers.get("If-None-Match") == etag:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            return
        body = data
        encoding = None
        if packed and "gzip" in (self.headers.get("Accept-Encoding") or "").lower():
            body = packed
            encoding = "gzip"
        content_type = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if content_type.startswith("text/") or content_type in (
            "application/javascript", "application/json", "image/svg+xml"
        ):
            content_type += "; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("ETag", etag)
        # no-cache: the browser keeps a copy but revalidates cheaply (304).
        self.send_header("Cache-Control", "no-cache")
        if encoding:
            self.send_header("Content-Encoding", encoding)
            self.send_header("Vary", "Accept-Encoding")
        self.end_headers()
        if not head:
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    # -- cassette player ---------------------------------------------------
    def proxy_cassette(self, method: str, path: str, query: str, head: bool = False):
        """Reverse-proxy the cassette player under the messenger origin.

        The player is a separate app with its own /api routes. Rewriting those
        to /cassette/api keeps one tunnel and one origin for both apps. It also
        means the player works when the messenger is opened locally on a phone.
        """
        upstream_path = path[len("/cassette"):] or "/"
        if query:
            upstream_path += "?" + query

        # Keep the service worker inert: its shell cache is built for the
        # player's own root and would cache proxied API replies here.
        if upstream_path.split("?", 1)[0] == "/sw.js":
            body = (
                b"self.addEventListener('install',e=>e.waitUntil(self.skipWaiting()));"
                b"self.addEventListener('activate',e=>e.waitUntil(self.clients.claim()));"
            )
            self.send_response(200)
            self.send_header("Content-Type", "application/javascript; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if not head:
                self.wfile.write(body)
            return

        length = 0
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        body = self.rfile.read(length) if length > 0 else None
        self._body_pending = False

        public_host = self.headers.get("X-Forwarded-Host") or self.headers.get("Host") or "localhost"
        proto = self.headers.get("X-Forwarded-Proto") or "http"
        hop = {
            "host", "connection", "accept-encoding", "content-length", "keep-alive",
            "proxy-authenticate", "proxy-authorization", "te", "trailer",
            "transfer-encoding", "upgrade",
        }
        headers = {
            key: value for key, value in self.headers.items()
            if key.lower() not in hop
        }
        headers.update({
            "Host": CASSETTE_UPSTREAM,
            "Accept-Encoding": "identity",
            "X-Casse-Public-Host": public_host,
            "X-Forwarded-Host": public_host,
            "X-Forwarded-Proto": proto,
        })
        if body is not None:
            headers["Content-Length"] = str(len(body))

        connection = None
        try:
            host, _, port = CASSETTE_UPSTREAM.partition(":")
            connection = http.client.HTTPConnection(host, int(port or 80), timeout=120)
            connection.request(method, upstream_path, body=body, headers=headers)
            upstream = connection.getresponse()
            payload = upstream.read()
            status = upstream.status
            response_headers = upstream.getheaders()
        except Exception:
            if "/api/" in upstream_path:
                return self.send_json(
                    {"ok": False, "error": "player_offline",
                     "message": "Кассетный плеер сейчас не запущен"}, 503,
                )
            page = (
                "<!doctype html><meta charset=utf-8><title>Кассетник не отвечает</title>"
                "<body bgcolor='#E6E4DF' text='#111111' font face='Times New Roman'>"
                "<table width=100% cellpadding=6><tr><td bgcolor='#7A0C12'>"
                "<font color='#FAF5E1'><b>КАССЕТНИК НЕ ОТВЕЧАЕТ</b></font></td></tr></table>"
                "<p><font>Запусти <b>player_server.py</b> и обнови страницу.</font></p>"
                "<p><a href='/cassette/winamp_casse_player.html'>Повторить</a></p>"
            ).encode("utf-8")
            self.send_response(503)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            if not head:
                self.wfile.write(page)
            return
        finally:
            try:
                connection.close()
            except Exception:
                pass

        content_type = ""
        for key, value in response_headers:
            if key.lower() == "content-type":
                content_type = value
                break
        if any(kind in content_type for kind in ("text/html", "javascript", "text/css")):
            payload = payload.replace(b"/api/", b"/cassette/api/")

        self.send_response(status)
        for key, value in response_headers:
            lower = key.lower()
            if lower in hop or lower in ("content-length", "content-encoding", "transfer-encoding"):
                continue
            if lower == "location" and value.startswith("/"):
                value = "/cassette" + value
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if not head:
            try:
                self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError):
                pass

    # -- API routing -------------------------------------------------------
    def handle_api(self, method: str, path: str, qs: dict):
        try:
            # Read JSON bodies before auth/validation so an error response can
            # still reuse the keep-alive connection. Uploads stream separately.
            if method == "POST" and not (path.endswith("/upload") or path in ("/api/media", "/api/avatar")):
                self._raw_body = self.read_body()

            if method == "POST" and path == "/api/visits":
                return self.api_visits()
            if method == "POST" and path == "/api/register":
                return self.api_register()
            if method == "POST" and path == "/api/login":
                return self.api_login()
            if method == "POST" and path == "/api/password-reset":
                return self.api_password_reset()

            user = self.current_user()
            if user is None:
                raise ApiError(401, "unauthorized", "Войдите в аккаунт")

            if method == "POST" and path == "/api/logout":
                return self.api_logout(user)
            if method == "GET" and path == "/api/me":
                return self.api_me(user)
            if method == "POST" and path == "/api/me/password":
                return self.api_change_password(user)
            if method == "GET" and path == "/api/users":
                return self.api_users(user, qs)
            if method == "POST" and path == "/api/status":
                return self.api_status(user)
            if method == "GET" and path == "/api/geo/weather":
                return self.api_geo_weather(user, qs)
            if method == "GET" and path == "/api/geo/news":
                return self.api_geo_news(user)
            if method == "GET" and path == "/api/chats":
                return self.api_chats(user)
            if method == "POST" and path == "/api/chats":
                return self.api_create_room(user)
            if method == "POST" and path == "/api/chats/join":
                return self.api_join_room(user)
            if method == "POST" and path == "/api/chats/dm":
                return self.api_dm(user)
            if method == "GET" and path == "/api/poll":
                return self.api_poll(user, qs)
            if method == "GET" and path == "/api/music/search":
                return self.api_music_search(user, qs)
            match = re.fullmatch(r"/api/music/(stream|thumb)/([A-Za-z0-9_-]{6,20})", path)
            if match and method in ("GET", "HEAD"):
                if match.group(1) == "stream":
                    return self.api_music_stream(match.group(2), head=(method == "HEAD"))
                return self.api_music_thumb(match.group(2))

            match = re.fullmatch(r"/api/chats/(\d+)/messages", path)
            if match:
                chat_id = int(match.group(1))
                if method == "GET":
                    return self.api_messages(user, chat_id, qs)
                if method == "POST":
                    return self.api_send(user, chat_id)
            match = re.fullmatch(r"/api/chats/(\d+)/messages/(\d+)", path)
            if match:
                chat_id = int(match.group(1))
                message_id = int(match.group(2))
                if method == "PATCH":
                    return self.api_edit_message(user, chat_id, message_id)
                if method == "DELETE":
                    return self.api_delete_message(user, chat_id, message_id)
            match = re.fullmatch(r"/api/chats/(\d+)/read", path)
            if match and method == "POST":
                return self.api_read(user, int(match.group(1)))
            match = re.fullmatch(r"/api/chats/(\d+)/typing", path)
            if match and method == "POST":
                return self.api_typing(user, int(match.group(1)))
            match = re.fullmatch(r"/api/chats/(\d+)", path)
            if match:
                chat_id = int(match.group(1))
                if method == "DELETE":
                    return self.api_delete_chat(user, chat_id)
                if method == "PATCH":
                    return self.api_rename_chat(user, chat_id)
            if method == "GET" and path == "/api/admin/users":
                return self.api_users_admin(user)
            match = re.fullmatch(r"/api/admin/users/(\d+)/role", path)
            if match and method == "POST":
                return self.api_set_role(user, int(match.group(1)))
            match = re.fullmatch(r"/api/chats/(\d+)/upload", path)
            if match and method == "POST":
                return self.api_upload(user, int(match.group(1)), qs)
            match = re.fullmatch(r"/api/chats/(\d+)/leave", path)
            if match and method == "POST":
                return self.api_leave(user, int(match.group(1)))
            match = re.fullmatch(r"/api/files/(\d+)", path)
            if match and method == "GET":
                return self.api_file(user, int(match.group(1)))

            if method == "POST" and path == "/api/media":
                return self.api_media_upload(user)
            if method == "POST" and path == "/api/avatar":
                return self.api_avatar_upload(user)
            if method == "GET" and path == "/api/wall":
                return self.api_wall(user, qs)
            if method == "POST" and path == "/api/wall":
                return self.api_wall_post(user)
            match = re.fullmatch(r"/api/wall/(\d+)/comments", path)
            if match and method == "POST":
                return self.api_wall_comment(user, int(match.group(1)))
            match = re.fullmatch(r"/api/wall/(\d+)/like", path)
            if match and method == "POST":
                return self.api_wall_like(user, int(match.group(1)))
            match = re.fullmatch(r"/api/wall/(\d+)/repost", path)
            if match and method == "POST":
                return self.api_wall_repost(user, int(match.group(1)))
            match = re.fullmatch(r"/api/wall/(\d+)", path)
            if match and method == "DELETE":
                return self.api_wall_delete(user, int(match.group(1)))
            if match and method == "PATCH":
                return self.api_wall_edit(user, int(match.group(1)))
            match = re.fullmatch(r"/api/(wall|feed)/comments/(\d+)", path)
            if match and method == "DELETE":
                return self.api_comment_delete(user, match.group(1), int(match.group(2)))
            if method == "GET" and path == "/api/feed":
                return self.api_feed(user)
            if method == "GET" and path == "/api/feed/friends":
                return self.api_feed_friends(user)
            if method == "POST" and path == "/api/feed":
                return self.api_feed_post(user)
            match = re.fullmatch(r"/api/feed/(\d+)/star", path)
            if match and method == "POST":
                return self.api_feed_star(user, int(match.group(1)))
            match = re.fullmatch(r"/api/feed/(\d+)/comments", path)
            if match and method == "POST":
                return self.api_feed_comment(user, int(match.group(1)))
            if method == "GET" and path == "/api/guestbook":
                return self.api_guestbook()
            if method == "POST" and path == "/api/guestbook":
                return self.api_guestbook_post(user)
            if method == "GET" and path == "/api/friends":
                return self.api_friends(user, qs)
            if method == "POST" and path == "/api/profile":
                return self.api_profile_update(user)
            match = re.fullmatch(r"/api/friends/(request|accept|decline|remove)", path)
            if match and method == "POST":
                return {
                    "request": self.api_friend_request,
                    "accept": self.api_friend_accept,
                    "decline": self.api_friend_decline,
                    "remove": self.api_friend_remove,
                }[match.group(1)](user)
            if method == "GET" and path == "/api/albums":
                return self.api_albums_list(user, qs)
            if method == "POST" and path == "/api/albums":
                return self.api_album_create(user)
            match = re.fullmatch(r"/api/albums/(\d+)/photos", path)
            if match and method == "POST":
                return self.api_album_add_photo(user, int(match.group(1)))
            match = re.fullmatch(r"/api/albums/(\d+)", path)
            if match and method == "GET":
                return self.api_album_get(user, int(match.group(1)))
            if match and method == "DELETE":
                return self.api_album_delete(user, int(match.group(1)))
            match = re.fullmatch(r"/api/photos/(\d+)", path)
            if match and method == "DELETE":
                return self.api_photo_delete(user, int(match.group(1)))
            if method == "GET" and path == "/api/notifications":
                return self.api_notifications(user)
            if method == "POST" and path == "/api/notifications/read":
                return self.api_notifications_read(user)
            if method == "GET" and path == "/api/publics":
                return self.api_publics(user)
            if method == "POST" and path == "/api/publics":
                return self.api_public_create(user)
            match = re.fullmatch(r"/api/publics/([a-z0-9-]+)", path)
            if match and method == "GET":
                return self.api_public(user, match.group(1))
            match = re.fullmatch(r"/api/publics/([a-z0-9-]+)/(join|leave|edit)", path)
            if match and method == "POST":
                return {
                    "join": self.api_public_join,
                    "leave": self.api_public_leave,
                    "edit": self.api_public_edit,
                }[match.group(2)](user, match.group(1))
            match = re.fullmatch(r"/api/publics/([a-z0-9-]+)/members/(\d+)/(role|remove)", path)
            if match and method == "POST":
                if match.group(3) == "role":
                    return self.api_public_member_role(user, match.group(1), int(match.group(2)))
                return self.api_public_member_remove(user, match.group(1), int(match.group(2)))
            match = re.fullmatch(r"/api/publics/([a-z0-9-]+)/posts/(\d+)/(pin|like)", path)
            if match and method == "POST":
                if match.group(3) == "pin":
                    return self.api_public_pin(user, match.group(1), int(match.group(2)))
                return self.api_public_like(user, match.group(1), int(match.group(2)))
            match = re.fullmatch(r"/api/publics/([a-z0-9-]+)/posts/(\d+)", path)
            if match and method == "DELETE":
                return self.api_public_delete_post(user, match.group(1), int(match.group(2)))
            match = re.fullmatch(r"/api/publics/([a-z0-9-]+)/posts", path)
            if match and method == "POST":
                return self.api_public_post(user, match.group(1))
            match = re.fullmatch(r"/api/publics/([a-z0-9-]+)/comments", path)
            if match and method == "POST":
                return self.api_public_comment(user, match.group(1))
            match = re.fullmatch(r"/api/publics/([a-z0-9-]+)/views", path)
            if match and method == "POST":
                return self.api_public_views(match.group(1))

            raise ApiError(404, "not_found", "Метод не найден")
        except ApiError as error:
            return self.send_error_json(error.status, error.code, error.message)
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception:
            traceback.print_exc()
            return self.send_error_json(500, "server_error", "Внутренняя ошибка сервера")

    # -- auth --------------------------------------------------------------
    def api_register(self):
        data = self.read_json()
        check_register_rate(client_ip_of(self))
        username = clean_username(data.get("username"))
        display = clean_display(data.get("displayName"), username)
        password = str(data.get("password") or "")
        if not re.fullmatch(r"[a-z0-9_]{3,24}", username):
            raise ApiError(400, "bad_username", "Логин: 3–24 символа, латиница, цифры и _")
        if len(password) < 6:
            raise ApiError(400, "bad_password", "Пароль минимум 6 символов")
        if len(password) > 200:
            raise ApiError(400, "bad_password", "Пароль слишком длинный")
        if query_one("SELECT 1 FROM users WHERE username=?", (username,)):
            raise ApiError(409, "username_taken", "Этот логин уже занят")
        salt, digest = hash_password(password, username=username)
        try:
            user_id = execute(
                """
                INSERT INTO users(username, display_name, password_salt, password_hash,
                                  avatar_color, status, created_at)
                VALUES(?,?,?,?,?,?,?)
                """,
                (username, display, salt, digest, avatar_for(username), "online", now()),
            )
        except sqlite3.IntegrityError:
            raise ApiError(409, "username_taken", "Этот логин уже занят")
        lobby_id = join_lobby(user_id)
        token = create_session(user_id)
        user = query_one("SELECT * FROM users WHERE id=?", (user_id,))
        insert_message(lobby_id, user_id, "system", f"Новый участник общего чата: {display}")
        return self.send_json(
            {"ok": True, "user": own_user(user), "chats": chats_payload(user_id)},
            200,
            cookie=session_cookie(token),
        )

    def api_password_reset(self):
        data = self.read_json()
        username = str(data.get("username") or "").strip()
        display = str(data.get("displayName") or "").strip()
        new = str(data.get("newPassword") or "")
        if not re.fullmatch(r"[a-z0-9_]{3,24}", username):
            raise ApiError(400, "bad_username", "Логин: 3–24 символа, латиница, цифры и _")
        if not display:
            raise ApiError(400, "bad_display", "Укажите имя")
        if len(new) < 6:
            raise ApiError(400, "bad_password", "Новый пароль минимум 6 символов")
        if len(new) > 200:
            raise ApiError(400, "bad_password", "Пароль слишком длинный")
        row = query_one("SELECT * FROM users WHERE username=?", (username,))
        if row is None:
            raise ApiError(401, "user_not_found", "Нет такого логина")
        if row["display_name"].strip().lower() != display.lower():
            raise ApiError(401, "bad_display", "Имя не совпадает")
        salt, digest = hash_password(new, username=username)
        execute(
            "UPDATE users SET password_salt=?, password_hash=? WHERE id=?",
            (salt, digest, row["id"]),
        )
        return self.send_json({"ok": True, "message": "Пароль изменён"})

    def api_login(self):
        data = self.read_json()
        username = clean_username(data.get("username"))
        password = str(data.get("password") or "")
        ip = self.client_address[0] if self.client_address else "?"
        self.check_login_limit(ip)
        row = query_one("SELECT * FROM users WHERE username=?", (username,))
        if row is None or not verify_password(
            password, row["password_salt"], row["password_hash"], username=row["username"]
        ):
            self.note_login_failure(ip)
            raise ApiError(401, "bad_credentials", "Неверный логин или пароль")
        if not row["password_salt"].startswith("v2:"):
            # Transparent upgrade: rehash the verified password bound to the login.
            new_salt, new_digest = hash_password(password, username=row["username"])
            execute(
                "UPDATE users SET password_salt=?, password_hash=? WHERE id=?",
                (new_salt, new_digest, row["id"]),
            )
        prune_sessions()
        token = create_session(row["id"])
        execute("UPDATE users SET last_seen=? WHERE id=?", (now(), row["id"]))
        fresh = query_one("SELECT * FROM users WHERE id=?", (row["id"],))
        return self.send_json(
            {"ok": True, "user": own_user(fresh), "chats": chats_payload(row["id"])},
            200,
            cookie=session_cookie(token),
        )

    def api_logout(self, user):
        token = self.cookie_token()
        if token:
            execute("DELETE FROM sessions WHERE token=?", (token,))
        return self.send_json(
            {"ok": True}, 200, cookie=session_cookie("", max_age=0)
        )

    def check_login_limit(self, ip: str):
        cutoff = now() - 300
        with _write_lock:
            attempts = [ts for ts in _login_failures.get(ip, []) if ts > cutoff]
            _login_failures[ip] = attempts
            if len(attempts) >= 12:
                raise ApiError(429, "too_many_attempts", "Слишком много попыток. Подождите 5 минут")

    def note_login_failure(self, ip: str):
        with _write_lock:
            _login_failures.setdefault(ip, []).append(now())

    # -- profile -----------------------------------------------------------
    def api_me(self, user):
        return self.send_json({"ok": True, "user": own_user(user), "chats": chats_payload(user["id"])})

    def api_users(self, user, qs: dict):
        term = clean_text(qs.get("q", ""), 60).lower()
        rows = query(
            "SELECT * FROM users WHERE id<>? AND username<>? ORDER BY last_seen DESC, display_name LIMIT 300",
            (user["id"], BOT_USERNAME),
        )
        if term:
            # SQLite's lower()/NOCASE only fold ASCII, so Cyrillic is filtered here.
            rows = [
                row for row in rows
                if term in row["display_name"].lower() or term in row["username"]
            ]
        rows = rows[:40]
        return self.send_json({"ok": True, "users": [public_user(row, user["id"]) for row in rows]})

    def api_status(self, user):
        data = self.read_json()
        status = str(data.get("status") or "online")
        if status not in STATUSES:
            raise ApiError(400, "bad_status", "Неизвестный статус")
        text = clean_text(data.get("text"), LIMITS["status"]).replace("\n", " ")
        execute("UPDATE users SET status=?, status_text=? WHERE id=?", (status, text, user["id"]))
        fresh = query_one("SELECT * FROM users WHERE id=?", (user["id"],))
        with _condition:
            _condition.notify_all()
        return self.send_json({"ok": True, "user": own_user(fresh)})

    def api_change_password(self, user):
        data = self.read_json()
        current = str(data.get("oldPassword") or "")
        new = str(data.get("newPassword") or "")
        if not verify_password(
            current, user["password_salt"], user["password_hash"], username=user["username"]
        ):
            raise ApiError(401, "bad_credentials", "Текущий пароль неверен")
        if len(new) < 6:
            raise ApiError(400, "bad_password", "Новый пароль минимум 6 символов")
        if len(new) > 200:
            raise ApiError(400, "bad_password", "Пароль слишком длинный")
        salt, digest = hash_password(new, username=user["username"])
        execute(
            "UPDATE users SET password_salt=?, password_hash=? WHERE id=?",
            (salt, digest, user["id"]),
        )
        return self.send_json({"ok": True, "message": "Пароль изменён"})

    # -- music -------------------------------------------------------------
    def api_music_search(self, user, qs: dict):
        term = clean_text(qs.get("q"), 120)
        if not term:
            return self.send_json({"ok": True, "tracks": []})
        if not ytdlp_available():
            raise ApiError(503, "music_unavailable", "yt-dlp не установлен на сервере")
        try:
            tracks = music_search(term)
        except ApiError:
            raise
        except Exception as exc:
            raise ApiError(502, "music_search_failed", f"Поиск не удался: {exc}") from exc
        return self.send_json({"ok": True, "tracks": tracks})

    def api_music_thumb(self, video_id: str):
        target = f"https://i.ytimg.com/vi/{video_id}/mqdefault.jpg"
        req = urllib.request.Request(target, headers={"User-Agent": MUSIC_UA})
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = resp.read()
                ctype = resp.headers.get("Content-Type", "image/jpeg")
        except Exception:
            raise ApiError(404, "thumb_not_found", "Обложка не найдена")
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "public, max-age=86400")
        self.end_headers()
        self.wfile.write(data)

    def api_music_stream(self, video_id: str, head: bool = False):
        try:
            url, _meta = music_resolve(video_id)
        except ApiError:
            raise
        except Exception as exc:
            raise ApiError(502, "music_unavailable", f"Не удалось получить поток: {exc}") from exc
        range_header = self.headers.get("Range")
        headers = {"User-Agent": MUSIC_UA, "Accept": "*/*"}
        if range_header:
            headers["Range"] = range_header
        req = urllib.request.Request(url, headers=headers, method="HEAD" if head else "GET")
        try:
            resp = urllib.request.urlopen(req, timeout=30)
        except urllib.error.HTTPError as err:
            resp = err
        except Exception as exc:
            raise ApiError(502, "music_unavailable", f"Стрим недоступен: {exc}") from exc
        try:
            self.send_response(resp.status if hasattr(resp, "status") else 200)
            for key in ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges"):
                value = resp.headers.get(key)
                if value:
                    self.send_header(key, value)
            if not resp.headers.get("Accept-Ranges"):
                self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if head:
                return
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    break
        finally:
            try:
                resp.close()
            except Exception:
                pass

    # -- admin/moderation --------------------------------------------------
    def require_staff(self, user):
        if not is_staff(user):
            raise ApiError(403, "forbidden", "Нужна роль модератора или админа")

    def require_admin(self, user):
        if not can_manage_roles(user):
            raise ApiError(403, "forbidden", "Нужна роль админа")

    def api_users_admin(self, user):
        self.require_admin(user)
        rows = query("SELECT * FROM users ORDER BY id ASC LIMIT 500")
        return self.send_json({"ok": True, "users": [own_user(r) if r["id"] == user["id"] else public_user(r, user["id"]) | {"chosenStatus": r["status"]} for r in rows]})

    def api_set_role(self, user, target_id: int):
        self.require_admin(user)
        data = self.read_json()
        role = str(data.get("role") or "user").strip().lower()
        if role not in ("user", "moderator", "admin", "owner"):
            raise ApiError(400, "bad_role", "Неизвестная роль")
        target = query_one("SELECT * FROM users WHERE id=?", (target_id,))
        if target is None:
            raise ApiError(404, "user_not_found", "Пользователь не найден")
        if role_of(target) == "owner" and role != "owner":
            owners = query_one("SELECT COUNT(*) AS n FROM users WHERE role='owner'", ())
            if owners and owners["n"] <= 1:
                raise ApiError(400, "last_owner", "Нельзя снять последнего владельца")
        execute("UPDATE users SET role=? WHERE id=?", (role, target_id))
        fresh = query_one("SELECT * FROM users WHERE id=?", (target_id,))
        with _condition:
            _condition.notify_all()
        return self.send_json({"ok": True, "user": public_user(fresh, user["id"])})

    def can_edit_delete_message(self, user, msg_row):
        if msg_row is None:
            return False
        if msg_row["user_id"] == user["id"]:
            return True
        return is_staff(user)

    def api_edit_message(self, user, chat_id: int, message_id: int):
        require_member(chat_id, user["id"])
        msg = query_one("SELECT * FROM messages WHERE id=? AND chat_id=?", (message_id, chat_id))
        if msg is None:
            raise ApiError(404, "message_not_found", "Сообщение не найдено")
        if not self.can_edit_delete_message(user, msg):
            raise ApiError(403, "forbidden", "Нельзя редактировать это сообщение")
        if msg["kind"] != "text":
            raise ApiError(400, "bad_kind", "Редактировать можно только текстовые сообщения")
        if msg["deleted_at"]:
            raise ApiError(400, "deleted", "Удалённое сообщение нельзя редактировать")
        data = self.read_json()
        body = clean_text(data.get("body"), LIMITS["message"])
        if not body:
            raise ApiError(400, "empty_message", "Сообщение пустое")
        execute("UPDATE messages SET body=?, edited_at=? WHERE id=?", (body, now(), message_id))
        row = query_one(MSG_SELECT + " WHERE msg.id=?", (message_id,))
        with _condition:
            _condition.notify_all()
        return self.send_json({"ok": True, "message": public_message(row, member_rows(chat_id), user["id"])})

    def api_delete_message(self, user, chat_id: int, message_id: int):
        require_member(chat_id, user["id"])
        msg = query_one("SELECT * FROM messages WHERE id=? AND chat_id=?", (message_id, chat_id))
        if msg is None:
            raise ApiError(404, "message_not_found", "Сообщение не найдено")
        if not self.can_edit_delete_message(user, msg):
            raise ApiError(403, "forbidden", "Нельзя удалить это сообщение")
        execute("UPDATE messages SET body='', deleted_at=?, edited_at=? WHERE id=?", (now(), now(), message_id))
        row = query_one(MSG_SELECT + " WHERE msg.id=?", (message_id,))
        with _condition:
            _condition.notify_all()
        return self.send_json({"ok": True, "message": public_message(row, member_rows(chat_id), user["id"])})

    def api_delete_chat(self, user, chat_id: int):
        chat = query_one("SELECT * FROM chats WHERE id=?", (chat_id,))
        if chat is None:
            raise ApiError(404, "chat_not_found", "Чат не найден")
        if chat["code"] == "LOBBY":
            raise ApiError(400, "lobby_protected", "Общий чат нельзя удалить")
        member = membership(chat_id, user["id"])
        if member is None and not is_staff(user):
            raise ApiError(403, "forbidden", "Нет доступа к чату")
        allowed = is_staff(user) or chat["owner_id"] == user["id"] or (member and member["role"] == "owner")
        if not allowed:
            raise ApiError(403, "forbidden", "Удалять чат может владелец чата или админ/модератор")
        execute("DELETE FROM messages WHERE chat_id=?", (chat_id,))
        execute("DELETE FROM chat_members WHERE chat_id=?", (chat_id,))
        execute("DELETE FROM chats WHERE id=?", (chat_id,))
        with _condition:
            _condition.notify_all()
        return self.send_json({"ok": True})

    def api_rename_chat(self, user, chat_id: int):
        chat = query_one("SELECT * FROM chats WHERE id=?", (chat_id,))
        if chat is None:
            raise ApiError(404, "chat_not_found", "Чат не найден")
        member = membership(chat_id, user["id"])
        if member is None and not is_staff(user):
            raise ApiError(403, "forbidden", "Нет доступа к чату")
        if not (is_staff(user) or chat["owner_id"] == user["id"] or (member and member["role"] == "owner")):
            raise ApiError(403, "forbidden", "Переименовывать чат может владелец чата или админ/модератор")
        if chat["kind"] != "room":
            raise ApiError(400, "bad_chat", "Переименовать можно только группу/комнату")
        data = self.read_json()
        title = clean_text(data.get("title"), LIMITS["room"]).replace("\n", " ")
        if not title:
            raise ApiError(400, "bad_title", "Введите название")
        execute("UPDATE chats SET title=? WHERE id=?", (title, chat_id))
        with _condition:
            _condition.notify_all()
        return self.send_json({"ok": True, "chat": chat_summary(query_one("SELECT * FROM chats WHERE id=?", (chat_id,)), user["id"])})

    # -- chats -------------------------------------------------------------
    def api_chats(self, user):
        return self.send_json({"ok": True, "chats": chats_payload(user["id"])})

    def api_create_room(self, user):
        data = self.read_json()
        title = clean_text(data.get("title"), LIMITS["room"]).replace("\n", " ")
        if not title:
            raise ApiError(400, "bad_title", "Введите название комнаты")
        code = new_room_code()
        chat_id = execute(
            "INSERT INTO chats(kind, title, code, owner_id, created_at) VALUES('room', ?, ?, ?, ?)",
            (title, code, user["id"], now()),
        )
        execute(
            "INSERT INTO chat_members(chat_id, user_id, role, joined_at) VALUES(?,?,?,?)",
            (chat_id, user["id"], "owner", now()),
        )
        insert_message(chat_id, user["id"], "system", f"Комната «{title}» создана")
        chat = query_one("SELECT * FROM chats WHERE id=?", (chat_id,))
        return self.send_json({"ok": True, "chat": chat_summary(chat, user["id"])})

    def api_join_room(self, user):
        data = self.read_json()
        code = clean_text(data.get("code"), 12).upper()
        chat = query_one("SELECT * FROM chats WHERE code=?", (code,))
        if chat is None:
            raise ApiError(404, "room_not_found", "Комната с таким кодом не найдена")
        existing = membership(chat["id"], user["id"])
        if existing is None:
            execute(
                "INSERT INTO chat_members(chat_id, user_id, role, joined_at) VALUES(?,?,?,?)",
                (chat["id"], user["id"], "member", now()),
            )
            insert_message(chat["id"], user["id"], "system", f"Новый участник: {user['display_name']}")
        return self.send_json({"ok": True, "chat": chat_summary(chat, user["id"]), "joined": existing is None})

    def api_dm(self, user):
        data = self.read_json()
        try:
            peer_id = int(data.get("userId"))
        except (TypeError, ValueError):
            raise ApiError(400, "bad_user", "Не выбран собеседник")
        if peer_id == user["id"] or query_one("SELECT 1 FROM users WHERE id=?", (peer_id,)) is None:
            raise ApiError(404, "user_not_found", "Пользователь не найден")
        chat_id = ensure_dm(user["id"], peer_id)
        chat = query_one("SELECT * FROM chats WHERE id=?", (chat_id,))
        return self.send_json({"ok": True, "chat": chat_summary(chat, user["id"])})

    def api_leave(self, user, chat_id: int):
        chat = require_member(chat_id, user["id"])
        execute("DELETE FROM chat_members WHERE chat_id=? AND user_id=?", (chat_id, user["id"]))
        remaining = query_one("SELECT COUNT(*) AS n FROM chat_members WHERE chat_id=?", (chat_id,))["n"]
        if remaining == 0 and chat["code"] != "LOBBY":
            execute("DELETE FROM chats WHERE id=?", (chat_id,))
        else:
            insert_message(chat_id, user["id"], "system", f"Участник вышел: {user['display_name']}")
        with _condition:
            _condition.notify_all()
        return self.send_json({"ok": True, "left": True, "chatKind": chat["kind"]})

    # -- messages ----------------------------------------------------------
    def api_messages(self, user, chat_id: int, qs: dict):
        require_member(chat_id, user["id"])
        after = int(qs.get("after") or 0)
        before = int(qs.get("before") or 0)
        rows = message_rows(chat_id, after=after, before=before)
        return self.send_json(
            {
                "ok": True,
                "messages": messages_payload(chat_id, user["id"], rows),
                "members": [public_user(m, user["id"]) for m in member_rows(chat_id)],
            }
        )

    def api_send(self, user, chat_id: int):
        require_member(chat_id, user["id"])
        data = self.read_json()
        body = clean_text(data.get("body"), LIMITS["message"])
        if not body:
            raise ApiError(400, "empty_message", "Сообщение пустое")
        check_send_rate(user, body)
        message_id = insert_message(chat_id, user["id"], "text", body)
        row = next(
            (r for r in message_rows(chat_id, after=message_id - 1, limit=1) if r["id"] == message_id),
            None,
        )
        return self.send_json(
            {"ok": True, "message": public_message(row, member_rows(chat_id), user["id"])}
        )

    def api_read(self, user, chat_id: int):
        require_member(chat_id, user["id"])
        data = self.read_json()
        try:
            message_id = int(data.get("messageId") or 0)
        except (TypeError, ValueError):
            message_id = 0
        if message_id:
            execute(
                "UPDATE chat_members SET last_read_id=MAX(last_read_id, ?) WHERE chat_id=? AND user_id=?",
                (message_id, chat_id, user["id"]),
            )
        else:
            last = query_one("SELECT MAX(id) AS id FROM messages WHERE chat_id=?", (chat_id,))["id"] or 0
            execute(
                "UPDATE chat_members SET last_read_id=MAX(last_read_id, ?) WHERE chat_id=? AND user_id=?",
                (last, chat_id, user["id"]),
            )
        with _condition:
            _condition.notify_all()
        return self.send_json({"ok": True})

    def api_typing(self, user, chat_id: int):
        require_member(chat_id, user["id"])
        with _lock_typing():
            _typing[(chat_id, user["id"])] = now()
        with _condition:
            _condition.notify_all()
        return self.send_json({"ok": True})

    def api_upload(self, user, chat_id: int, qs: dict):
        require_member(chat_id, user["id"])
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ApiError(400, "bad_length", "Неверная длина файла")
        if length <= 0:
            raise ApiError(400, "empty_file", "Файл пустой")
        if length > MAX_UPLOAD:
            raise ApiError(413, "too_large", "Файл больше 50 МБ")

        raw_name = clean_text(qs.get("name") or "file", 200)
        safe_name = re.sub(r"[^\w.\- ()\[\]]+", "_", raw_name, flags=re.UNICODE) or "file"
        suffix = Path(safe_name).suffix[:12]
        stored = secrets.token_hex(12) + suffix
        target = UPLOADS / stored
        mime = (self.headers.get("Content-Type") or "").split(";")[0].strip()
        if not mime or mime == "application/octet-stream":
            mime = mimetypes.guess_type(safe_name)[0] or "application/octet-stream"

        remaining = length
        try:
            with target.open("wb") as handle:
                while remaining > 0:
                    chunk = self.rfile.read(min(65536, remaining))
                    if not chunk:
                        raise ApiError(400, "short_body", "Файл пришёл не полностью")
                    handle.write(chunk)
                    remaining -= len(chunk)
            self._body_pending = False
            file_id = execute(
                "INSERT INTO files(owner_id, name, stored, size, mime, created_at) VALUES(?,?,?,?,?,?)",
                (user["id"], raw_name or safe_name, stored, length, mime, now()),
            )
            message_id = insert_message(chat_id, user["id"], "file", "", file_id)
            row = next(
                (r for r in message_rows(chat_id, after=message_id - 1, limit=1) if r["id"] == message_id),
                None,
            )
            return self.send_json(
                {"ok": True, "message": public_message(row, member_rows(chat_id), user["id"])}
            )
        except Exception:
            target.unlink(missing_ok=True)
            raise

    def api_file(self, user, file_id: int):
        row = query_one("SELECT * FROM files WHERE id=?", (file_id,))
        if row is None:
            raise ApiError(404, "file_not_found", "Файл не найден")
        allowed = query_one(
            """
            SELECT 1 FROM messages m JOIN chat_members cm ON cm.chat_id = m.chat_id
            WHERE m.file_id=? AND cm.user_id=? LIMIT 1
            """,
            (file_id, user["id"]),
        )
        if allowed is None:
            raise ApiError(403, "forbidden", "Нет доступа к файлу")
        path = UPLOADS / row["stored"]
        if not path.is_file():
            raise ApiError(404, "file_not_found", "Файл не найден на диске")

        inline = row["mime"].startswith(("image/", "audio/", "video/")) or row["mime"] == "application/pdf"
        disposition = "inline" if inline else "attachment"
        self.send_response(200)
        self.send_header("Content-Type", row["mime"])
        self.send_header("Content-Length", str(row["size"]))
        self.send_header(
            "Content-Disposition",
            f"{disposition}; filename*=UTF-8''{quote(row['name'])}",
        )
        self.send_header("Cache-Control", "private, max-age=86400")
        self.end_headers()
        try:
            with path.open("rb") as handle:
                shutil.copyfileobj(handle, self.wfile)
        except (BrokenPipeError, ConnectionResetError):
            pass

    # -- retro pages -------------------------------------------------------
    def api_visits(self):
        total = bump_counter("visits")
        today = bump_counter("visits:" + time.strftime("%Y-%m-%d"))
        return self.send_json({"ok": True, "count": total, "today": today})

    # -- geolocation widgets: real weather + news digest ---------------------
    WMO_TEXTS = {
        0: ("☀", "Ясно"), 1: ("🌤", "Преимущественно ясно"),
        2: ("⛅", "Переменная облачность"), 3: ("☁", "Пасмурно"),
        45: ("🌫", "Туман"), 48: ("🌫", "Туман с изморозью"),
        51: ("🌦", "Лёгкая морось"), 53: ("🌦", "Морось"), 55: ("🌦", "Сильная морось"),
        56: ("🌧", "Ледяная морось"), 57: ("🌧", "Ледяная морось"),
        61: ("🌧", "Дождь"), 63: ("🌧", "Дождь"), 65: ("🌧", "Сильный дождь"),
        66: ("🌧", "Ледяной дождь"), 67: ("🌧", "Ледяной дождь"),
        71: ("🌨", "Снег"), 73: ("🌨", "Снег"), 75: ("🌨", "Сильный снег"),
        77: ("🌨", "Снежные зёрна"),
        80: ("🌦", "Ливень"), 81: ("🌧", "Ливень"), 82: ("🌧", "Сильный ливень"),
        85: ("🌨", "Снег"), 86: ("🌨", "Снегопад"),
        95: ("⛈", "Гроза"), 96: ("⛈", "Гроза с градом"), 99: ("⛈", "Гроза с градом"),
    }

    def api_geo_weather(self, user, qs):
        try:
            lat = float(qs.get("lat") or 0)
            lon = float(qs.get("lon") or 0)
        except ValueError:
            raise ApiError(400, "bad_coords", "Неверные координаты")
        if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
            raise ApiError(400, "bad_coords", "Неверные координаты")
        url = (
            "https://api.open-meteo.com/v1/forecast"
            f"?latitude={lat:.4f}&longitude={lon:.4f}"
            "&current=temperature_2m,relative_humidity_2m,apparent_temperature,weather_code,wind_speed_10m"
            "&timezone=auto"
        )
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Govorilka2003/1.0"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                payload = json.loads(resp.read().decode("utf-8", "replace"))
        except Exception as error:
            raise ApiError(502, "weather_unavailable", f"Погода недоступна: {error}")
        current = payload.get("current") or {}
        code = int(current.get("weather_code") or 0)
        icon, text = self.WMO_TEXTS.get(code, ("☁", "Неизвестно"))
        return self.send_json({
            "ok": True,
            "temp": current.get("temperature_2m"),
            "feelsLike": current.get("apparent_temperature"),
            "humidity": current.get("relative_humidity_2m"),
            "wind": current.get("wind_speed_10m"),
            "code": code, "icon": icon, "text": text,
            "time": current.get("time"),
            "timezone": payload.get("timezone"),
            "source": "Open-Meteo",
        })

    _news_cache: tuple[float, list] = (0.0, [])

    def api_geo_news(self, user):
        stamp, cached = self._news_cache
        if cached and now() - stamp < 600:
            return self.send_json({"ok": True, "items": cached, "source": "Lenta.ru"})
        try:
            req = urllib.request.Request(
                "https://lenta.ru/rss/news", headers={"User-Agent": "Govorilka2003/1.0"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                raw = resp.read()
            root_el = ET.fromstring(raw)
        except Exception as error:
            raise ApiError(502, "news_unavailable", f"Новости недоступны: {error}")
        items = []
        for item in root_el.iter("item"):
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            if not title or not link:
                continue
            when = None
            pub = (item.findtext("pubDate") or "").strip()
            try:
                when = email.utils.parsedate_to_datetime(pub).timestamp()
            except Exception:
                when = None
            items.append({"title": title, "link": link, "date": when})
            if len(items) >= 8:
                break
        type(self)._news_cache = (now(), items)
        return self.send_json({"ok": True, "items": items, "source": "Lenta.ru"})

    def api_media_upload(self, user):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ApiError(400, "bad_length", "Неверная длина файла")
        if length <= 0:
            raise ApiError(400, "empty_file", "Файл пустой")
        if length > 10 * 1024 * 1024:
            raise ApiError(413, "too_large", "Картинка больше 10 МБ")
        mime = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        ext = {
            "image/jpeg": ".jpg", "image/png": ".png",
            "image/gif": ".gif", "image/webp": ".webp",
        }.get(mime)
        if ext is None:
            raise ApiError(400, "bad_image", "Только jpg, png, gif или webp")
        stored = secrets.token_hex(10) + ext
        target = MEDIA / stored
        remaining = length
        try:
            with target.open("wb") as handle:
                while remaining > 0:
                    chunk = self.rfile.read(min(65536, remaining))
                    if not chunk:
                        raise ApiError(400, "short_body", "Картинка пришла не полностью")
                    handle.write(chunk)
                    remaining -= len(chunk)
            self._body_pending = False
        except Exception:
            target.unlink(missing_ok=True)
            raise
        return self.send_json({"ok": True, "name": stored, "url": f"/media/{stored}"})

    def api_avatar_upload(self, user):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ApiError(400, "bad_length", "Неверная длина файла")
        if length <= 0:
            raise ApiError(400, "empty_file", "Файл пустой")
        if length > 2 * 1024 * 1024:
            raise ApiError(413, "too_large", "Аватар больше 2 МБ")
        mime = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        ext = {
            "image/jpeg": ".jpg", "image/png": ".png",
            "image/gif": ".gif", "image/webp": ".webp",
        }.get(mime)
        if ext is None:
            raise ApiError(400, "bad_image", "Только jpg, png, gif или webp")
        stored = secrets.token_hex(10) + ext
        target = MEDIA / stored
        remaining = length
        try:
            with target.open("wb") as handle:
                while remaining > 0:
                    chunk = self.rfile.read(min(65536, remaining))
                    if not chunk:
                        raise ApiError(400, "short_body", "Картинка пришла не полностью")
                    handle.write(chunk)
                    remaining -= len(chunk)
            self._body_pending = False
        except Exception:
            target.unlink(missing_ok=True)
            raise
        old = user["avatar"]
        execute("UPDATE users SET avatar=? WHERE id=?", (stored, user["id"]))
        if old and old != stored:
            try:
                (MEDIA / old).unlink(missing_ok=True)
            except OSError:
                pass
        row = query_one("SELECT * FROM users WHERE id=?", (user["id"],))
        return self.send_json({"ok": True, "user": own_user(row), "url": f"/media/{stored}"})

    WALL_SELECT = """
        SELECT w.*, a.display_name AS author_name, a.username AS author_username,
               a.avatar AS author_avatar, a.avatar_color AS author_color, a.status AS author_status,
               o.username AS owner_username
        FROM wall_posts w
        JOIN users o ON o.id = w.user_id
        LEFT JOIN users a ON a.id = COALESCE(w.author_id, w.user_id)
    """

    def api_wall(self, user, qs):
        username = clean_username(qs.get("user") or user["username"])
        target = query_one("SELECT * FROM users WHERE username=?", (username,))
        if target is None:
            raise ApiError(404, "user_not_found", "Пользователь не найден")
        rows = query(
            self.WALL_SELECT + " WHERE w.user_id=? ORDER BY w.id DESC LIMIT 60",
            (target["id"],),
        )
        counts = query_one(
            """
            SELECT
              (SELECT COUNT(*) FROM wall_posts WHERE user_id=?) AS wall_posts,
              (SELECT COUNT(*) FROM wall_comments c JOIN wall_posts w ON w.id=c.post_id
                WHERE w.user_id=?) AS wall_comments,
              (SELECT COUNT(*) FROM feed_posts WHERE user_id=?) AS feed_posts,
              (SELECT COUNT(*) FROM publics WHERE owner_id=?) AS publics,
              (SELECT COUNT(*) FROM guestbook WHERE user_id=?) AS guestbook,
              (SELECT COUNT(*) FROM friendships WHERE status='friends' AND (user_low=? OR user_high=?)) AS friends
            """,
            (target["id"],) * 5 + (target["id"], target["id"]),
        )
        photos = [
            r["image"] for r in query(
                """
                SELECT image, created_at FROM (
                    SELECT image, created_at FROM wall_posts
                     WHERE user_id=? AND image IS NOT NULL
                    UNION ALL
                    SELECT image, created_at FROM feed_posts
                     WHERE user_id=? AND image IS NOT NULL
                ) ORDER BY created_at DESC LIMIT 24
                """,
                (target["id"], target["id"]),
            )
        ]
        return self.send_json({
            "ok": True,
            "user": public_user(target, user["id"]),
            "isMe": target["id"] == user["id"],
            "joinedAt": target["created_at"],
            "friendship": friendship_status(user["id"], target["id"]),
            "profileInfo": {
                "birthday": target["birthday"] or "",
                "city": target["city"] or "",
                "about": target["about"] or "",
            },
            "stats": {
                "wallPosts": counts["wall_posts"],
                "wallComments": counts["wall_comments"],
                "feedPosts": counts["feed_posts"],
                "publics": counts["publics"],
                "guestbook": counts["guestbook"],
                "friends": counts["friends"],
            },
            "photos": photos,
            "posts": [wall_post_json(row, user["id"]) for row in rows],
        })

    def api_wall_post(self, user):
        data = self.read_json()
        body = clean_text(data.get("body"), 2000)
        image = validate_image(data.get("image"))
        if not body and not image:
            raise ApiError(400, "empty_post", "Напишите что-нибудь или прикрепите картинку")
        owner = user
        target_name = (data.get("user") or "").strip()
        if target_name:
            owner = query_one("SELECT * FROM users WHERE username=?", (target_name,))
            if owner is None:
                raise ApiError(404, "user_not_found", "Пользователь не найден")
        post_id = execute(
            "INSERT INTO wall_posts(user_id, author_id, body, image, created_at) VALUES(?,?,?,?,?)",
            (owner["id"], user["id"], body, image, now()),
        )
        if owner["id"] != user["id"]:
            notify(owner["id"], "wall_post", user,
                   f"{user['display_name']} написал на вашей стене", f"/profile/{owner['username']}")
        row = query_one(self.WALL_SELECT + " WHERE w.id=?", (post_id,))
        return self.send_json({"ok": True, "post": wall_post_json(row, user["id"])})

    def api_wall_comment(self, user, post_id: int):
        post_row = query_one("SELECT * FROM wall_posts WHERE id=?", (post_id,))
        if post_row is None:
            raise ApiError(404, "post_not_found", "Запись не найдена")
        data = self.read_json()
        body = clean_text(data.get("body"), 1000)
        if not body:
            raise ApiError(400, "empty_comment", "Пустой комментарий")
        if data.get("anon"):
            name = clean_display(data.get("name"), "Аноним")
            execute(
                "INSERT INTO wall_comments(post_id,user_id,anon_name,body,created_at) VALUES(?,NULL,?,?,?)",
                (post_id, name, body, now()),
            )
        else:
            execute(
                "INSERT INTO wall_comments(post_id,user_id,body,created_at) VALUES(?,?,?,?)",
                (post_id, user["id"], body, now()),
            )
        if not data.get("anon"):
            owner_row = query_one("SELECT username FROM users WHERE id=?", (post_row["user_id"],))
            if owner_row:
                notify(post_row["user_id"], "wall_comment", user,
                       f"{user['display_name']} прокомментировал вашу запись",
                       f"/profile/{owner_row['username']}")
        return self.send_json({"ok": True})

    def api_wall_like(self, user, post_id: int):
        post_row = query_one("SELECT * FROM wall_posts WHERE id=?", (post_id,))
        if post_row is None:
            raise ApiError(404, "post_not_found", "Запись не найдена")
        existing = query_one(
            "SELECT 1 FROM wall_likes WHERE post_id=? AND user_id=?", (post_id, user["id"])
        )
        if existing:
            execute("DELETE FROM wall_likes WHERE post_id=? AND user_id=?", (post_id, user["id"]))
            liked = False
        else:
            execute(
                "INSERT INTO wall_likes(post_id,user_id,created_at) VALUES(?,?,?)",
                (post_id, user["id"], now()),
            )
            owner_row = query_one("SELECT username FROM users WHERE id=?", (post_row["user_id"],))
            if owner_row:
                notify(post_row["user_id"], "wall_like", user,
                       f"{user['display_name']} понравилась ваша запись",
                       f"/profile/{owner_row['username']}")
            liked = True
        count = query_one("SELECT COUNT(*) AS n FROM wall_likes WHERE post_id=?", (post_id,))["n"]
        return self.send_json({"ok": True, "liked": liked, "likes": count})

    def api_profile_update(self, user):
        data = self.read_json()
        birthday = clean_text(data.get("birthday"), 10).replace("\n", " ")
        if birthday:
            try:
                parsed = datetime.date.fromisoformat(birthday)
            except ValueError:
                raise ApiError(400, "bad_birthday", "Дата рождения — в формате ГГГГ-ММ-ДД")
            if not (1950 <= parsed.year <= datetime.date.today().year):
                raise ApiError(400, "bad_birthday", "Год рождения должен быть от 1950 до нынешнего")
            birthday = parsed.isoformat()
        city = clean_text(data.get("city"), 60).replace("\n", " ")
        about = clean_text(data.get("about"), 500)
        execute(
            "UPDATE users SET birthday=?, city=?, about=? WHERE id=?",
            (birthday, city, about, user["id"]),
        )
        fresh = query_one("SELECT * FROM users WHERE id=?", (user["id"],))
        return self.send_json({"ok": True, "user": own_user(fresh)})

    def _friend_target(self, user):
        data = self.read_json()
        name = clean_username(data.get("username"))
        target = query_one("SELECT * FROM users WHERE username=?", (name,))
        if target is None:
            raise ApiError(404, "user_not_found", "Пользователь не найден")
        if target["id"] == user["id"]:
            raise ApiError(400, "self_friend", "Себя в друзья не добавляют")
        if target["username"] == BOT_USERNAME:
            raise ApiError(400, "bot_friend", "Сторожевой бот в друзья не записывается")
        return target

    def api_friend_request(self, user):
        target = self._friend_target(user)
        low, high = friendship_pair(user["id"], target["id"])
        row = query_one(
            "SELECT * FROM friendships WHERE user_low=? AND user_high=?", (low, high)
        )
        if row is not None:
            if row["status"] == "friends":
                raise ApiError(409, "already_friends", "Вы уже друзья")
            if row["initiator_id"] == user["id"]:
                raise ApiError(409, "already_sent", "Заявка уже отправлена")
            execute(
                "UPDATE friendships SET status='friends' WHERE user_low=? AND user_high=?",
                (low, high),
            )
            notify(row["initiator_id"], "friend_accept", user,
                   f"{user['display_name']} теперь ваш друг", f"/profile/{user['username']}")
            return self.send_json({"ok": True, "status": "friends"})
        execute(
            "INSERT INTO friendships(user_low,user_high,initiator_id,status,created_at) "
            "VALUES(?,?,?,'pending',?)",
            (low, high, user["id"], now()),
        )
        notify(target["id"], "friend_request", user,
               f"{user['display_name']} хочет с вами дружить", f"/profile/{user['username']}")
        return self.send_json({"ok": True, "status": "outgoing"})

    def api_friend_accept(self, user):
        target = self._friend_target(user)
        low, high = friendship_pair(user["id"], target["id"])
        row = query_one(
            "SELECT * FROM friendships WHERE user_low=? AND user_high=?", (low, high)
        )
        if row is None or row["status"] != "pending" or row["initiator_id"] == user["id"]:
            raise ApiError(404, "no_request", "Нет входящей заявки")
        execute(
            "UPDATE friendships SET status='friends' WHERE user_low=? AND user_high=?",
            (low, high),
        )
        notify(row["initiator_id"], "friend_accept", user,
               f"{user['display_name']} теперь ваш друг", f"/profile/{user['username']}")
        return self.send_json({"ok": True, "status": "friends"})

    def api_friend_decline(self, user):
        target = self._friend_target(user)
        low, high = friendship_pair(user["id"], target["id"])
        row = query_one(
            "SELECT * FROM friendships WHERE user_low=? AND user_high=?", (low, high)
        )
        if row is None or row["status"] != "pending" or row["initiator_id"] == user["id"]:
            raise ApiError(404, "no_request", "Нет входящей заявки")
        execute("DELETE FROM friendships WHERE user_low=? AND user_high=?", (low, high))
        return self.send_json({"ok": True, "status": "none"})

    def api_friend_remove(self, user):
        target = self._friend_target(user)
        low, high = friendship_pair(user["id"], target["id"])
        execute("DELETE FROM friendships WHERE user_low=? AND user_high=?", (low, high))
        return self.send_json({"ok": True, "status": "none"})

    def api_friends(self, user, qs):
        name = clean_username(qs.get("user") or user["username"])
        target = query_one("SELECT * FROM users WHERE username=?", (name,))
        if target is None:
            raise ApiError(404, "user_not_found", "Пользователь не найден")
        people = users_by_ids(friend_ids(target["id"]))
        friends = [public_user(people[i], user["id"]) for i in sorted(people)]
        birthdays_soon = []
        if target["id"] == user["id"]:
            today = datetime.date.today()
            for person in people.values():
                parts = (person["birthday"] or "").split("-")
                if len(parts) != 3:
                    continue
                try:
                    month, day = int(parts[1]), int(parts[2])
                    upcoming = datetime.date(today.year, month, day)
                except ValueError:
                    continue
                if upcoming < today:
                    try:
                        upcoming = upcoming.replace(year=today.year + 1)
                    except ValueError:
                        upcoming = datetime.date(today.year + 1, month, 28)
                days_left = (upcoming - today).days
                if days_left <= 14:
                    birthdays_soon.append({
                        "username": person["username"],
                        "displayName": person["display_name"],
                        "birthday": person["birthday"],
                        "inDays": days_left,
                    })
            birthdays_soon.sort(key=lambda item: item["inDays"])
        incoming, outgoing = [], []
        if target["id"] == user["id"]:
            rows = query(
                "SELECT * FROM friendships WHERE status='pending' AND (user_low=? OR user_high=?)",
                (user["id"], user["id"]),
            )
            others = [
                r["user_high"] if r["user_low"] == user["id"] else r["user_low"] for r in rows
            ]
            people = users_by_ids(others)
            for row in rows:
                other_id = row["user_high"] if row["user_low"] == user["id"] else row["user_low"]
                person = people.get(other_id)
                if person is None:
                    continue
                item = public_user(person, user["id"])
                if row["initiator_id"] == user["id"]:
                    outgoing.append(item)
                else:
                    incoming.append(item)
        return self.send_json({
            "ok": True,
            "isMe": target["id"] == user["id"],
            "friends": friends,
            "incoming": incoming,
            "outgoing": outgoing,
            "birthdaysSoon": birthdays_soon,
        })

    def api_feed_friends(self, user):
        ids = friend_ids(user["id"])
        if not ids:
            return self.send_json({"ok": True, "posts": []})
        marks = ",".join("?" for _ in ids)
        rows = query(
            self.FEED_SELECT + f" WHERE f.user_id IN ({marks}) ORDER BY f.id DESC LIMIT 60",
            tuple(ids),
        )
        return self.send_json({"ok": True, "posts": [feed_post_json(r, user["id"]) for r in rows]})

    def api_wall_delete(self, user, post_id: int):
        post = query_one("SELECT * FROM wall_posts WHERE id=?", (post_id,))
        if post is None:
            raise ApiError(404, "post_not_found", "Запись не найдена")
        author_id = post["author_id"] or post["user_id"]
        if user["id"] not in (author_id, post["user_id"]) and not is_staff(user):
            raise ApiError(403, "forbidden", "Нельзя удалить чужую запись")
        execute("DELETE FROM wall_posts WHERE id=?", (post_id,))
        return self.send_json({"ok": True})

    def api_wall_repost(self, user, post_id: int):
        original = query_one(self.WALL_SELECT + " WHERE w.id=?", (post_id,))
        if original is None:
            raise ApiError(404, "post_not_found", "Запись не найдена")
        new_id = execute(
            "INSERT INTO wall_posts(user_id,author_id,body,image,repost_of,created_at) "
            "VALUES(?,?,?,?,?,?)",
            (user["id"], user["id"], original["body"], original["image"], post_id, now()),
        )
        author_id = original["author_id"] or original["user_id"]
        notify(author_id, "wall_repost", user,
               f"{user['display_name']} поделился вашей записью", f"/profile/{user['username']}")
        row = query_one(self.WALL_SELECT + " WHERE w.id=?", (new_id,))
        return self.send_json({"ok": True, "post": wall_post_json(row, user["id"])})

    def api_comment_delete(self, user, kind: str, comment_id: int):
        table = "wall_comments" if kind == "wall" else "feed_comments"
        comment = query_one(f"SELECT * FROM {table} WHERE id=?", (comment_id,))
        if comment is None:
            raise ApiError(404, "comment_not_found", "Комментарий не найден")
        if comment["user_id"] != user["id"] and not is_staff(user):
            raise ApiError(403, "forbidden", "Нельзя удалить чужой комментарий")
        execute(f"DELETE FROM {table} WHERE id=?", (comment_id,))
        return self.send_json({"ok": True})

    def api_notifications(self, user):
        rows = query(
            "SELECT * FROM notifications WHERE user_id=? ORDER BY id DESC LIMIT 30",
            (user["id"],),
        )
        unread = query_one(
            "SELECT COUNT(*) AS n FROM notifications WHERE user_id=? AND is_read=0",
            (user["id"],),
        )["n"]
        people = users_by_ids([r["actor_id"] for r in rows])
        items = []
        for row in rows:
            actor = people.get(row["actor_id"]) if row["actor_id"] else None
            items.append({
                "id": row["id"],
                "kind": row["kind"],
                "text": row["text"],
                "link": row["link"],
                "read": bool(row["is_read"]),
                "createdAt": row["created_at"],
                "actor": (
                    {
                        "username": actor["username"],
                        "displayName": actor["display_name"],
                        "avatar": actor["avatar"] or "",
                        "avatarColor": actor["avatar_color"],
                    } if actor else None
                ),
            })
        return self.send_json({"ok": True, "items": items, "unread": unread})

    def api_notifications_read(self, user):
        execute(
            "UPDATE notifications SET is_read=1 WHERE user_id=? AND is_read=0",
            (user["id"],),
        )
        return self.send_json({"ok": True, "unread": 0})

    def api_albums_list(self, user, qs):
        name = clean_username(qs.get("user") or user["username"])
        target = query_one("SELECT * FROM users WHERE username=?", (name,))
        if target is None:
            raise ApiError(404, "user_not_found", "Пользователь не найден")
        rows = query("SELECT * FROM albums WHERE user_id=? ORDER BY id ASC", (target["id"],))
        albums = []
        for row in rows:
            stats = query_one(
                "SELECT COUNT(*) AS n, (SELECT name FROM photos WHERE album_id=? ORDER BY id ASC LIMIT 1) AS cover "
                "FROM photos WHERE album_id=?",
                (row["id"], row["id"]),
            )
            albums.append({
                "id": row["id"], "title": row["title"],
                "photoCount": stats["n"], "cover": stats["cover"] or "",
                "createdAt": row["created_at"],
            })
        return self.send_json({
            "ok": True, "isMe": target["id"] == user["id"],
            "owner": public_user(target, user["id"]), "albums": albums,
        })

    def api_album_create(self, user):
        data = self.read_json()
        title = clean_text(data.get("title"), 60).replace("\n", " ")
        if not title:
            raise ApiError(400, "empty_title", "Название альбома пустое")
        album_id = execute(
            "INSERT INTO albums(user_id,title,created_at) VALUES(?,?,?)",
            (user["id"], title, now()),
        )
        return self.send_json({"ok": True, "album": {"id": album_id, "title": title}})

    def _album_row(self, album_id):
        row = query_one(
            "SELECT a.*, u.username AS owner_username FROM albums a JOIN users u ON u.id=a.user_id WHERE a.id=?",
            (album_id,),
        )
        if row is None:
            raise ApiError(404, "album_not_found", "Альбом не найден")
        return row

    def api_album_get(self, user, album_id):
        album = self._album_row(album_id)
        photos = query("SELECT * FROM photos WHERE album_id=? ORDER BY id DESC", (album_id,))
        return self.send_json({
            "ok": True, "isMe": album["user_id"] == user["id"],
            "album": {
                "id": album["id"], "title": album["title"],
                "ownerId": album["user_id"], "ownerUsername": album["owner_username"],
                "createdAt": album["created_at"],
            },
            "photos": [
                {"id": p["id"], "name": p["name"], "createdAt": p["created_at"]}
                for p in photos
            ],
        })

    def api_album_add_photo(self, user, album_id):
        album = self._album_row(album_id)
        if album["user_id"] != user["id"]:
            raise ApiError(403, "forbidden", "Можно добавлять фото только в свои альбомы")
        data = self.read_json()
        image = validate_image(data.get("image"))
        if not image:
            raise ApiError(400, "bad_image", "Не выбрано фото")
        photo_id = execute(
            "INSERT INTO photos(user_id,album_id,name,created_at) VALUES(?,?,?,?)",
            (user["id"], album_id, image, now()),
        )
        return self.send_json({"ok": True, "photo": {"id": photo_id, "name": image}})

    def api_album_delete(self, user, album_id):
        album = self._album_row(album_id)
        if album["user_id"] != user["id"]:
            raise ApiError(403, "forbidden", "Нельзя удалить чужой альбом")
        execute("DELETE FROM albums WHERE id=?", (album_id,))
        return self.send_json({"ok": True})

    def api_photo_delete(self, user, photo_id):
        photo = query_one("SELECT * FROM photos WHERE id=?", (photo_id,))
        if photo is None:
            raise ApiError(404, "photo_not_found", "Фото не найдено")
        if photo["user_id"] != user["id"] and not is_staff(user):
            raise ApiError(403, "forbidden", "Нельзя удалить чужое фото")
        execute("DELETE FROM photos WHERE id=?", (photo_id,))
        return self.send_json({"ok": True})

    def api_wall_edit(self, user, post_id: int):
        post = query_one("SELECT * FROM wall_posts WHERE id=?", (post_id,))
        if post is None:
            raise ApiError(404, "post_not_found", "Запись не найдена")
        author_id = post["author_id"] or post["user_id"]
        if author_id != user["id"]:
            raise ApiError(403, "forbidden", "Редактировать можно только свою запись")
        data = self.read_json()
        body = clean_text(data.get("body"), 2000)
        if not body and not post["image"]:
            raise ApiError(400, "empty_post", "Запись пустая")
        execute("UPDATE wall_posts SET body=? WHERE id=?", (body, post_id))
        row = query_one(self.WALL_SELECT + " WHERE w.id=?", (post_id,))
        return self.send_json({"ok": True, "post": wall_post_json(row, user["id"])})

    FEED_SELECT = """
        SELECT f.*, u.display_name AS author_name, u.username AS author_username,
               u.avatar AS author_avatar, u.avatar_color AS author_color, u.status AS author_status,
               (SELECT COUNT(*) FROM stars s WHERE s.post_id=f.id) AS star_count
        FROM feed_posts f JOIN users u ON u.id=f.user_id
    """

    def api_feed(self, user):
        rows = query(self.FEED_SELECT + " ORDER BY f.id DESC LIMIT 60")
        return self.send_json({"ok": True, "posts": [feed_post_json(row, user["id"]) for row in rows]})

    def api_feed_post(self, user):
        data = self.read_json()
        title = clean_text(data.get("title"), 120).replace("\n", " ")
        body = clean_text(data.get("body"), 5000)
        image = validate_image(data.get("image"))
        if not body and not image:
            raise ApiError(400, "empty_post", "Пустой пост")
        post_id = execute(
            "INSERT INTO feed_posts(user_id,title,body,image,created_at) VALUES(?,?,?,?,?)",
            (user["id"], title, body, image, now()),
        )
        row = query_one(self.FEED_SELECT + " WHERE f.id=?", (post_id,))
        return self.send_json({"ok": True, "post": feed_post_json(row, user["id"])})

    def api_feed_star(self, user, post_id: int):
        post_row = query_one("SELECT * FROM feed_posts WHERE id=?", (post_id,))
        if post_row is None:
            raise ApiError(404, "post_not_found", "Пост не найден")
        existing = query_one(
            "SELECT 1 FROM stars WHERE post_id=? AND user_id=?", (post_id, user["id"])
        )
        if existing:
            execute("DELETE FROM stars WHERE post_id=? AND user_id=?", (post_id, user["id"]))
            starred = False
        else:
            execute(
                "INSERT INTO stars(post_id,user_id,created_at) VALUES(?,?,?)",
                (post_id, user["id"], now()),
            )
            notify(post_row["user_id"], "feed_star", user,
                   f"{user['display_name']} оценил ваш пост", "/feed")
            starred = True
        count = query_one("SELECT COUNT(*) AS n FROM stars WHERE post_id=?", (post_id,))["n"]
        return self.send_json({"ok": True, "starred": starred, "count": count})

    def api_feed_comment(self, user, post_id: int):
        post_row = query_one("SELECT * FROM feed_posts WHERE id=?", (post_id,))
        if post_row is None:
            raise ApiError(404, "post_not_found", "Пост не найден")
        data = self.read_json()
        body = clean_text(data.get("body"), 1000)
        if not body:
            raise ApiError(400, "empty_comment", "Пустой комментарий")
        if data.get("anon"):
            name = clean_display(data.get("name"), "Аноним")
            execute(
                "INSERT INTO feed_comments(post_id,user_id,anon_name,body,created_at) VALUES(?,NULL,?,?,?)",
                (post_id, name, body, now()),
            )
        else:
            execute(
                "INSERT INTO feed_comments(post_id,user_id,body,created_at) VALUES(?,?,?,?)",
                (post_id, user["id"], body, now()),
            )
        if not data.get("anon"):
            notify(post_row["user_id"], "feed_comment", user,
                   f"{user['display_name']} прокомментировал ваш пост", "/feed")
        return self.send_json({"ok": True})

    def api_guestbook(self):
        rows = query(
            """
            SELECT g.*, u.username AS user_username FROM guestbook g
            LEFT JOIN users u ON u.id=g.user_id ORDER BY g.id DESC LIMIT 100
            """
        )
        entries = [
            {
                "id": row["id"], "name": row["name"], "homepage": row["homepage"],
                "body": row["body"], "createdAt": row["created_at"],
                "username": row["user_username"],
            }
            for row in rows
        ]
        return self.send_json({"ok": True, "entries": entries})

    def api_guestbook_post(self, user):
        data = self.read_json()
        body = clean_text(data.get("body"), 1000)
        if not body:
            raise ApiError(400, "empty_entry", "Напишите сообщение")
        name = clean_display(data.get("name"), user["display_name"])
        homepage = homepage_url(data.get("homepage"))
        user_id = None if data.get("anon") else user["id"]
        execute(
            "INSERT INTO guestbook(user_id,name,homepage,body,created_at) VALUES(?,?,?,?,?)",
            (user_id, name, homepage, body, now()),
        )
        return self.send_json({"ok": True})

    def api_publics(self, user):
        rows = query(
            "SELECT p.*, u.display_name AS owner_name FROM publics p LEFT JOIN users u ON u.id=p.owner_id ORDER BY p.id"
        )
        publics = []
        for row in rows:
            with public_db(row["slug"]) as conn:
                posts = conn.execute("SELECT COUNT(*) AS n FROM posts").fetchone()["n"]
                views = conn.execute("SELECT COALESCE(SUM(count),0) AS n FROM views").fetchone()["n"]
            role = public_role(row["id"], user["id"])
            publics.append({
                "slug": row["slug"], "title": row["title"], "description": row["description"],
                "avatar": row["avatar"] or "",
                "ownerName": row["owner_name"], "createdAt": row["created_at"],
                "postCount": posts, "viewCount": views,
                "memberCount": public_member_count(row["id"]),
                "myRole": role,
                "myRoleLabel": PUBLIC_ROLE_LABEL.get(role) if role else None,
                "joined": role is not None,
            })
        return self.send_json({"ok": True, "publics": publics})

    def api_public_create(self, user):
        data = self.read_json()
        title = clean_text(data.get("title"), 60).replace("\n", " ")
        description = clean_text(data.get("description"), 200).replace("\n", " ")
        if len(title) < 2:
            raise ApiError(400, "bad_title", "Название минимум 2 символа")
        row = create_public(title, description, user["id"])
        return self.send_json({
            "ok": True,
            "public": {"slug": row["slug"], "title": row["title"], "avatar": row["avatar"] or ""},
        })

    def api_public(self, user, slug: str):
        row = public_row(slug)
        role = public_role(row["id"], user["id"])
        members = public_members_json(row["id"])
        member_count = public_member_count(row["id"])
        with public_db(slug) as conn:
            posts = conn.execute(
                """
                SELECT p.*, COALESCE(v.count,0) AS views,
                       (SELECT COUNT(*) FROM likes l WHERE l.post_id=p.id) AS like_count,
                       (SELECT COUNT(*) FROM likes l WHERE l.post_id=p.id AND l.user_id=?) AS liked
                FROM posts p LEFT JOIN views v ON v.post_id=p.id
                ORDER BY p.pinned DESC, p.id DESC
                """,
                (user["id"],),
            ).fetchall()
            # One query for every comment instead of one per post.
            post_ids = [post["id"] for post in posts]
            comment_rows = []
            if post_ids:
                marks = ",".join("?" for _ in post_ids)
                comment_rows = conn.execute(
                    f"SELECT * FROM comments WHERE post_id IN ({marks}) ORDER BY id", tuple(post_ids)
                ).fetchall()
            post_comments = {}
            for comment in comment_rows:
                post_comments.setdefault(comment["post_id"], []).append(comment)
            total_posts = conn.execute("SELECT COUNT(*) AS n FROM posts").fetchone()["n"]
            total_views = conn.execute("SELECT COALESCE(SUM(count),0) AS n FROM views").fetchone()["n"]

        people = users_by_ids(
            [p["author_id"] for p in posts] + [c["author_id"] for c in comment_rows]
        )

        def person_json(person_id, fallback_name):
            person = people.get(person_id)
            if person is None:
                return {
                    "displayName": fallback_name, "username": None,
                    "avatar": "", "avatarColor": "#7A0C12",
                }
            data = public_user(person)
            return {
                "displayName": data["displayName"], "username": data["username"],
                "avatar": data["avatar"], "avatarColor": data["avatarColor"],
            }

        post_list = []
        for post in posts:
            comments = post_comments.get(post["id"], [])
            post_list.append({
                "id": post["id"],
                "authorId": post["author_id"],
                "authorName": post["author_name"],
                "author": person_json(post["author_id"], post["author_name"]),
                "title": post["title"],
                "body": post["body"],
                "image": post["image"],
                "createdAt": post["created_at"],
                "views": post["views"],
                "likes": post["like_count"],
                "liked": bool(post["liked"]),
                "pinned": bool(post["pinned"]),
                "comments": [
                    {
                        "id": c["id"], "name": c["author_name"], "body": c["body"],
                        "createdAt": c["created_at"], "anon": bool(c["is_anon"]),
                        "author": person_json(c["author_id"], c["author_name"]),
                    }
                    for c in comments
                ],
            })
        return self.send_json({
            "ok": True,
            "public": {
                "slug": row["slug"], "title": row["title"], "description": row["description"],
                "avatar": row["avatar"] or "",
                "ownerName": row["owner_name"], "createdAt": row["created_at"],
                "memberCount": member_count,
                "myRole": role,
                "myRoleLabel": PUBLIC_ROLE_LABEL.get(role) if role else None,
                "permissions": public_permissions(role),
            },
            "members": members,
            "stats": {"members": member_count, "posts": total_posts, "views": total_views},
            "posts": post_list,
        })

    def api_public_post(self, user, slug: str):
        row = public_row(slug)
        require_public_role(row["id"], user["id"], ("owner", "admin", "moderator", "member"))
        data = self.read_json()
        title = clean_text(data.get("title"), 120).replace("\n", " ")
        body = clean_text(data.get("body"), 5000)
        image = validate_image(data.get("image"))
        if not body and not image:
            raise ApiError(400, "empty_post", "Пустой пост")
        with public_db(slug) as conn:
            cur = conn.execute(
                "INSERT INTO posts(author_id,author_name,title,body,image,created_at) VALUES(?,?,?,?,?,?)",
                (user["id"], user["display_name"], title, body, image, now()),
            )
            conn.execute("INSERT OR IGNORE INTO views(post_id,count) VALUES(?,0)", (cur.lastrowid,))
        return self.send_json({"ok": True})

    def api_public_comment(self, user, slug: str):
        if query_one("SELECT 1 FROM publics WHERE slug=?", (slug,)) is None:
            raise ApiError(404, "public_not_found", "Паблик не найден")
        data = self.read_json()
        try:
            post_id = int(data.get("postId") or 0)
        except (TypeError, ValueError):
            post_id = 0
        body = clean_text(data.get("body"), 1000)
        if not body:
            raise ApiError(400, "empty_comment", "Пустой комментарий")
        anon = bool(data.get("anon"))
        name = clean_display(data.get("name"), "Аноним") if anon else user["display_name"]
        with public_db(slug) as conn:
            if conn.execute("SELECT 1 FROM posts WHERE id=?", (post_id,)).fetchone() is None:
                raise ApiError(404, "post_not_found", "Запись не найдена")
            conn.execute(
                "INSERT INTO comments(post_id,author_id,author_name,body,is_anon,created_at) VALUES(?,?,?,?,?,?)",
                (post_id, None if anon else user["id"], name, body, 1 if anon else 0, now()),
            )
        return self.send_json({"ok": True})

    def api_public_join(self, user, slug: str):
        row = public_row(slug)
        role = public_role(row["id"], user["id"])
        if role is None:
            execute(
                "INSERT INTO public_members(public_id,user_id,role,joined_at) VALUES(?,?,'member',?)",
                (row["id"], user["id"], now()),
            )
            role = "member"
        return self.send_json({
            "ok": True, "joined": True, "myRole": role,
            "myRoleLabel": PUBLIC_ROLE_LABEL.get(role), "memberCount": public_member_count(row["id"]),
        })

    def api_public_leave(self, user, slug: str):
        row = public_row(slug)
        role = public_role(row["id"], user["id"])
        if role == "owner":
            raise ApiError(400, "owner_cannot_leave", "Владелец не может выйти: передайте паблик другому")
        if role is not None:
            execute("DELETE FROM public_members WHERE public_id=? AND user_id=?", (row["id"], user["id"]))
        return self.send_json({"ok": True, "joined": False, "memberCount": public_member_count(row["id"])})

    def api_public_edit(self, user, slug: str):
        row = public_row(slug)
        require_public_role(row["id"], user["id"], ("owner", "admin"))
        data = self.read_json()
        sets, params = [], []
        if "title" in data:
            title = clean_text(data.get("title"), 60).replace("\n", " ")
            if len(title) < 2:
                raise ApiError(400, "bad_title", "Название минимум 2 символа")
            sets.append("title=?")
            params.append(title)
        if "description" in data:
            sets.append("description=?")
            params.append(clean_text(data.get("description"), 200).replace("\n", " "))
        if "avatar" in data:
            sets.append("avatar=?")
            params.append(validate_image(data.get("avatar")))
        if sets:
            execute(f"UPDATE publics SET {', '.join(sets)} WHERE id=?", (*params, row["id"]))
        return self.send_json({"ok": True})

    def api_public_member_role(self, user, slug: str, member_id: int):
        row = public_row(slug)
        actor = require_public_role(row["id"], user["id"], ("owner", "admin"))
        data = self.read_json()
        new_role = str(data.get("role") or "")
        if new_role not in ("admin", "moderator", "member"):
            raise ApiError(400, "bad_role", "Неверная роль")
        target = public_role(row["id"], member_id)
        if target is None:
            raise ApiError(404, "member_not_found", "Участник не найден")
        if target == "owner":
            raise ApiError(403, "forbidden", "Роль владельца не меняется")
        if actor != "owner" and (target == "admin" or new_role == "admin"):
            raise ApiError(403, "forbidden", "Только владелец назначает админов")
        execute(
            "UPDATE public_members SET role=? WHERE public_id=? AND user_id=?",
            (new_role, row["id"], member_id),
        )
        return self.send_json({"ok": True, "role": new_role, "roleLabel": PUBLIC_ROLE_LABEL.get(new_role)})

    def api_public_member_remove(self, user, slug: str, member_id: int):
        row = public_row(slug)
        actor = require_public_role(row["id"], user["id"], ("owner", "admin"))
        target = public_role(row["id"], member_id)
        if target is None:
            raise ApiError(404, "member_not_found", "Участник не найден")
        if target == "owner":
            raise ApiError(403, "forbidden", "Владельца нельзя исключить")
        if target == "admin" and actor != "owner":
            raise ApiError(403, "forbidden", "Только владелец исключает админов")
        execute("DELETE FROM public_members WHERE public_id=? AND user_id=?", (row["id"], member_id))
        return self.send_json({"ok": True, "memberCount": public_member_count(row["id"])})

    def api_public_pin(self, user, slug: str, post_id: int):
        row = public_row(slug)
        require_public_role(row["id"], user["id"], ("owner", "admin", "moderator"))
        with public_db(slug) as conn:
            post = conn.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone()
            if post is None:
                raise ApiError(404, "post_not_found", "Запись не найдена")
            pinned = 0 if post["pinned"] else 1
            conn.execute("UPDATE posts SET pinned=0")
            if pinned:
                conn.execute("UPDATE posts SET pinned=1 WHERE id=?", (post_id,))
        return self.send_json({"ok": True, "pinned": bool(pinned)})

    def api_public_like(self, user, slug: str, post_id: int):
        public_row(slug)
        with public_db(slug) as conn:
            if conn.execute("SELECT 1 FROM posts WHERE id=?", (post_id,)).fetchone() is None:
                raise ApiError(404, "post_not_found", "Запись не найдена")
            existing = conn.execute(
                "SELECT 1 FROM likes WHERE post_id=? AND user_id=?", (post_id, user["id"])
            ).fetchone()
            if existing:
                conn.execute("DELETE FROM likes WHERE post_id=? AND user_id=?", (post_id, user["id"]))
                liked = False
            else:
                conn.execute(
                    "INSERT INTO likes(post_id,user_id,created_at) VALUES(?,?,?)",
                    (post_id, user["id"], now()),
                )
                liked = True
            count = conn.execute("SELECT COUNT(*) AS n FROM likes WHERE post_id=?", (post_id,)).fetchone()["n"]
        return self.send_json({"ok": True, "liked": liked, "likes": count})

    def api_public_delete_post(self, user, slug: str, post_id: int):
        row = public_row(slug)
        role = public_role(row["id"], user["id"])
        with public_db(slug) as conn:
            post = conn.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone()
            if post is None:
                raise ApiError(404, "post_not_found", "Запись не найдена")
            allowed = role in ("owner", "admin", "moderator") or post["author_id"] == user["id"]
            if not allowed:
                raise ApiError(403, "forbidden", "Нельзя удалить чужую запись")
            conn.execute("DELETE FROM comments WHERE post_id=?", (post_id,))
            conn.execute("DELETE FROM likes WHERE post_id=?", (post_id,))
            conn.execute("DELETE FROM views WHERE post_id=?", (post_id,))
            conn.execute("DELETE FROM posts WHERE id=?", (post_id,))
        return self.send_json({"ok": True})

    def api_public_views(self, slug: str):
        if query_one("SELECT 1 FROM publics WHERE slug=?", (slug,)) is None:
            raise ApiError(404, "public_not_found", "Паблик не найден")
        data = self.read_json()
        raw_ids = data.get("postIds") if isinstance(data.get("postIds"), list) else []
        post_ids = []
        for value in raw_ids[:100]:
            try:
                post_ids.append(int(value))
            except (TypeError, ValueError):
                continue
        with public_db(slug) as conn:
            for post_id in post_ids:
                conn.execute(
                    "INSERT INTO views(post_id,count) VALUES(?,1) "
                    "ON CONFLICT(post_id) DO UPDATE SET count = count + 1",
                    (post_id,),
                )
        return self.send_json({"ok": True})

    def serve_media(self, name: str, head: bool = False):
        try:
            path = media_path(name)
        except ApiError as error:
            return self.send_error_json(error.status, error.code, error.message)
        mime = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "public, max-age=86400")
        self.end_headers()
        if not head:
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

    # -- player proxy (Boltalka music) -------------------------------------
    def proxy_player_api(self, method: str, upstream_path: str, parsed: urllib.parse.ParseResult, head: bool = False):
        path = upstream_path or '/api/'
        if not path.startswith('/'):
            path = '/' + path
        target = CASSETTE_UPSTREAM + path
        qs = parsed.query
        if qs:
            target += '?' + qs
        body = None
        headers = {}
        ctype = self.headers.get('Content-Type')
        if ctype:
            headers['Content-Type'] = ctype
        accept = self.headers.get('Accept')
        if accept:
            headers['Accept'] = accept
        cookie = self.headers.get('Cookie')
        if cookie:
            headers['Cookie'] = cookie
        ua = self.headers.get('User-Agent')
        if ua:
            headers['User-Agent'] = ua
        rng = self.headers.get('Range')
        if rng:
            headers['Range'] = rng
        if method in ('POST', 'PUT', 'PATCH'):
            length = int(self.headers.get('Content-Length') or 0)
            body = self.rfile.read(length) if length > 0 else b''
            self._body_pending = False
        req = urllib.request.Request(target, data=body, method='HEAD' if head else method, headers=headers)
        try:
            resp = urllib.request.urlopen(req, timeout=60)
        except urllib.error.HTTPError as err:
            resp = err
        except Exception:
            return self.send_error_json(502, 'player_unavailable', 'Кассетный плеер не запущен на 127.0.0.1:8765')

        try:
            status = resp.status
            resp_headers = list(resp.headers.items())
            self.send_response(status)
            hop = {'connection', 'keep-alive', 'proxy-authenticate', 'proxy-authorization',
                   'te', 'trailers', 'transfer-encoding', 'upgrade'}
            for key, value in resp_headers:
                lk = key.lower()
                if lk in hop:
                    continue
                if lk == 'set-cookie':
                    self.send_header('Set-Cookie', value)
                else:
                    self.send_header(key, value)
            self.end_headers()
            if head or method == 'HEAD':
                return
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    break
        finally:
            try:
                resp.close()
            except Exception:
                pass

    # -- long polling ------------------------------------------------------
    def api_poll(self, user, qs: dict):
        try:
            chat_id = int(qs.get("chatId") or 0)
            after = int(qs.get("after") or 0)
            wait = min(max(float(qs.get("wait") or 25), 0), 30) if chat_id else 0.0
        except ValueError:
            raise ApiError(400, "bad_poll", "Неверные параметры")

        if chat_id:
            require_member(chat_id, user["id"])
        deadline = now() + wait
        while True:
            touch_user(user["id"], minimum_gap=20.0)
            rows = message_rows(chat_id, after=after) if chat_id else []
            typing = typing_names(chat_id, user["id"]) if chat_id else []
            if rows or typing or wait <= 0:
                break
            remaining = deadline - now()
            if remaining <= 0:
                break
            with _condition:
                _condition.wait(min(remaining, 5.0))

        payload = {
            "ok": True,
            "serverTime": now(),
            "messages": messages_payload(chat_id, user["id"], rows) if chat_id else [],
            "chats": chats_payload(user["id"]),
            "typing": typing,
            "reads": (
                {str(m["id"]): (m["last_read_id"] or 0) for m in member_rows(chat_id)}
                if chat_id else {}
            ),
        }
        return self.send_json(payload)


# --------------------------------------------------------------------------
def main() -> None:
    init_db()
    ensure_lobby()
    seed_counter()
    seed_publics()
    seed_guestbook()
    if os.environ.get("GOVORILKA_BOT", "1") != "0":
        ensure_watchbot()
        threading.Thread(target=_watchbot_loop, daemon=True, name="watchbot").start()
        print(f"Невидимый watchbot активен: {BOT_USERNAME}")
    if KEEPALIVE_URL:
        threading.Thread(target=_keepalive_loop, daemon=True, name="keepalive").start()
        print("Keepalive включён:", KEEPALIVE_URL)
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"Говорилка запущена: http://{HOST}:{PORT}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nОстановлено")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()

