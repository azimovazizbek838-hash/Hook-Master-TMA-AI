"""
HookMaster AI - Telegram Stars to'lovi va 30 kunlik Pro muddati (server tomoni).

Asosiy qoidalar:
  * Foydalanuvchi kimligi FAQAT Telegram initData imzosidan olinadi (HMAC tekshiruvi). Brauzerdan kelgan
    "user_id" ga ishonilmaydi.
  * Pro muddati serverda saqlanadi (har bir Telegram ID uchun alohida) va faqat Telegram to'lovni
    tasdiqlaganda (successful_payment) uzayadi. Ilovaga qayta kirish muddatni o'zgartirmaydi.
  * Har bir to'lov (telegram_payment_charge_id) faqat bir marta hisoblanadi.

Saqlash: ixtiyoriy UPSTASH_REDIS_REST_URL + UPSTASH_REDIS_REST_TOKEN (Render'ning bepul diskida
fayllar redeploy'da o'chadi, shuning uchun to'lov yozuvlari uchun Upstash tavsiya etiladi).
Aks holda SQLite fayl (DB_PATH, standart: ./data/hookmaster.db).
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.parse import parse_qsl

logger = logging.getLogger("hookmaster.pay")

# --------------------------------------------------------------------------
# Sozlamalar
# --------------------------------------------------------------------------
STARS_PRICE = int(os.getenv("STARS_PRICE", "599"))          # Telegram Stars
PRO_DAYS = int(os.getenv("PRO_DAYS", "30"))                  # bitta to'lov = 30 kun
RENEW_WINDOW_DAYS = int(os.getenv("RENEW_WINDOW_DAYS", "3"))  # muddat tugashiga shuncha kun qolganda qayta to'lash mumkin
FREE_ATTEMPTS = int(os.getenv("FREE_ATTEMPTS", "1"))         # har bir foydalanuvchiga bepul urinish
INITDATA_MAX_AGE = int(os.getenv("INITDATA_MAX_AGE", str(24 * 3600)))
PAYLOAD_PREFIX = "pro30"

# Bepul Early Access davri tugash vaqti (ISO, vaqt zonasi bilan). Bo'sh qiymat = bepul davr yo'q.
# Standart: 2026-12-25 kuni Toshkent vaqti bilan oxirigacha.
FREE_LAUNCH_END = os.getenv("FREE_LAUNCH_END", "2026-12-25T23:59:59+05:00").strip()


def _parse_end() -> Optional[float]:
    if not FREE_LAUNCH_END:
        return None
    try:
        return datetime.fromisoformat(FREE_LAUNCH_END).timestamp()
    except ValueError:
        logger.error("FREE_LAUNCH_END noto'g'ri formatda (%r); bepul davr o'chirildi.", FREE_LAUNCH_END)
        return None


_FREE_END_TS = _parse_end()


def free_launch_active(now: Optional[float] = None) -> bool:
    return _FREE_END_TS is not None and (now or time.time()) < _FREE_END_TS


# --------------------------------------------------------------------------
# Telegram initData tekshiruvi
# --------------------------------------------------------------------------
def verify_init_data(init_data: str, bot_token: str, max_age: int = INITDATA_MAX_AGE,
                     now: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """To'g'ri imzolangan bo'lsa Telegram user dict (id, first_name, ...) qaytaradi, aks holda None."""
    if not init_data or not bot_token:
        return None
    try:
        pairs = dict(parse_qsl(init_data, keep_blank_values=True, strict_parsing=True))
    except ValueError:
        return None
    received = pairs.pop("hash", None)
    if not received:
        return None
    check_string = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    expected = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, received):
        return None
    try:
        auth_date = int(pairs.get("auth_date", "0"))
    except ValueError:
        return None
    if auth_date <= 0 or (now or time.time()) - auth_date > max_age:
        return None
    try:
        user = json.loads(pairs.get("user", ""))
    except (ValueError, TypeError):
        return None
    if not isinstance(user, dict) or not isinstance(user.get("id"), int):
        return None
    return user


# --------------------------------------------------------------------------
# Saqlash (kalit-qiymat): SQLite yoki Upstash Redis (REST)
# --------------------------------------------------------------------------
class SqliteKV:
    def __init__(self, path: str):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=FULL")
        self._db.execute("CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT NOT NULL)")
        self._mu = asyncio.Lock()

    def _get(self, k: str) -> Optional[str]:
        row = self._db.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return row[0] if row else None

    async def get(self, k: str) -> Optional[str]:
        async with self._mu:
            return await asyncio.to_thread(self._get, k)

    async def set(self, k: str, v: str) -> None:
        async with self._mu:
            await asyncio.to_thread(self._db.execute, "INSERT INTO kv(k,v) VALUES(?,?) "
                                    "ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))

    async def setnx(self, k: str, v: str) -> bool:
        async with self._mu:
            cur = await asyncio.to_thread(self._db.execute, "INSERT OR IGNORE INTO kv(k,v) VALUES(?,?)", (k, v))
            return cur.rowcount == 1

    async def incr(self, k: str, by: int = 1) -> int:
        def run() -> int:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                cur = int(self._get(k) or 0) + by
                self._db.execute("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                                 (k, str(cur)))
                self._db.execute("COMMIT")
                return cur
            except Exception:
                self._db.execute("ROLLBACK")
                raise
        async with self._mu:
            return await asyncio.to_thread(run)


class UpstashKV:
    """Upstash Redis REST API (https://upstash.com/docs/redis/features/restapi)."""

    def __init__(self, url: str, token: str, http: Any):
        self._url, self._token, self._http = url.rstrip("/"), token, http

    async def _cmd(self, *args: Any) -> Any:
        r = await self._http.post(self._url, headers={"Authorization": f"Bearer {self._token}"},
                                  json=[str(a) for a in args], timeout=10.0)
        r.raise_for_status()
        body = r.json()
        if "error" in body:
            raise RuntimeError(f"Upstash: {body['error']}")
        return body.get("result")

    async def get(self, k: str) -> Optional[str]:
        return await self._cmd("GET", k)

    async def set(self, k: str, v: str) -> None:
        await self._cmd("SET", k, v)

    async def setnx(self, k: str, v: str) -> bool:
        return (await self._cmd("SET", k, v, "NX")) == "OK"

    async def incr(self, k: str, by: int = 1) -> int:
        return int(await self._cmd("INCRBY", k, by))


def make_store(http: Any = None):
    url = os.getenv("UPSTASH_REDIS_REST_URL", "").strip()
    token = os.getenv("UPSTASH_REDIS_REST_TOKEN", "").strip()
    if url and token and http is not None:
        logger.info("To'lov yozuvlari: Upstash Redis")
        return UpstashKV(url, token, http)
    path = os.getenv("DB_PATH", "data/hookmaster.db")
    logger.warning("To'lov yozuvlari SQLite faylda (%s). Render bepul diskida fayl redeploy'da o'chadi - "
                   "UPSTASH_REDIS_REST_URL/TOKEN yoki Render Disk ishlating.", path)
    return SqliteKV(path)


# --------------------------------------------------------------------------
# Biznes mantiqi
# --------------------------------------------------------------------------
class Ledger:
    def __init__(self, kv):
        self.kv = kv
        self._lock = asyncio.Lock()   # bitta jarayon ichida bir vaqtda grant/reserve to'qnashmasligi uchun

    # ---- Pro ----
    async def pro_until(self, uid: int) -> float:
        return float(await self.kv.get(f"pro:{uid}") or 0)

    async def status(self, uid: Optional[int]) -> Dict[str, Any]:
        now = time.time()
        until = await self.pro_until(uid) if uid else 0.0
        active = until > now
        return {
            "is_pro": active,
            "pro_until": int(until) if active else None,
            "days_left": max(0, int((until - now + 86399) // 86400)) if active else 0,
            "can_renew": (not active) or (until - now) <= RENEW_WINDOW_DAYS * 86400,
        }

    async def grant(self, uid: int, charge_id: str, amount: int) -> Tuple[bool, float]:
        """Muvaffaqiyatli to'lovni bir marta hisoblaydi. (yangi_berildi, tugash_vaqti) qaytaradi."""
        async with self._lock:
            prior = await self.kv.get(f"charge:{charge_id}")
            if prior:
                return False, float(json.loads(prior).get("until", 0))
            now = time.time()
            base = max(await self.pro_until(uid), now)      # muddat tugamagan bo'lsa ustiga qo'shiladi
            until = base + PRO_DAYS * 86400
            await self.kv.set(f"pro:{uid}", repr(until))
            await self.kv.set(f"charge:{charge_id}", json.dumps(
                {"uid": uid, "amount": amount, "paid_at": int(now), "until": until}))
            logger.info("PRO berildi: uid=%s charge=%s amount=%s until=%s", uid, charge_id, amount,
                        datetime.fromtimestamp(until, timezone.utc).isoformat())
            return True, until

    # ---- Bepul urinishlar ----
    async def free_used(self, key: str) -> int:
        return int(await self.kv.get(f"free:{key}") or 0)

    async def reserve_free(self, key: str) -> bool:
        async with self._lock:
            if await self.free_used(key) >= FREE_ATTEMPTS:
                return False
            await self.kv.incr(f"free:{key}", 1)
            return True

    async def refund_free(self, key: str) -> None:
        async with self._lock:
            if await self.free_used(key) > 0:
                await self.kv.incr(f"free:{key}", -1)


def invoice_payload(uid: int) -> str:
    return f"{PAYLOAD_PREFIX}:{uid}"


def parse_payload(payload: str) -> Optional[int]:
    try:
        prefix, uid = payload.split(":", 1)
        return int(uid) if prefix == PAYLOAD_PREFIX else None
    except (ValueError, AttributeError):
        return None
