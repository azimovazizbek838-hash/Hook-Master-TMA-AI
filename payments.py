"""
HookMaster AI - Telegram Stars obunalari (Pro 499 / Full Access 599) va bepul limit (server tomoni).

Asosiy qoidalar:
  * Foydalanuvchi kimligi FAQAT Telegram initData imzosidan olinadi (HMAC tekshiruvi). Brauzerdan kelgan
    "user_id" ga ishonilmaydi.
  * Obuna muddati serverda saqlanadi (har bir Telegram ID va har bir reja uchun alohida) va faqat Telegram
    to'lovni tasdiqlaganda (successful_payment) o'zgaradi. Ilovaga qayta kirish muddatni o'zgartirmaydi.
  * Obunalar Telegram'ning haqiqiy takroriy Stars obunasi (30 kun): Telegram har 30 kunda o'zi qayta yechadi.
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
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qsl

logger = logging.getLogger("hookmaster.pay")

# --------------------------------------------------------------------------
# Sozlamalar
# --------------------------------------------------------------------------
ALL_TONES = ("viral", "funny", "educational", "controversial", "energy")
FREE_TONES = ("viral", "funny")
SUB_PERIOD_SECONDS = 2592000                    # Telegram obunasi faqat 30 kun (2592000 s) bo'lishi mumkin
PRO_DAYS = 30
FREE_LIMIT = int(os.getenv("FREE_LIMIT", "5"))               # bepul generatsiyalar soni (har siklda)
FREE_CYCLE_DAYS = int(os.getenv("FREE_CYCLE_DAYS", "30"))    # bepul limit shuncha kunda qayta tiklanadi
INITDATA_MAX_AGE = int(os.getenv("INITDATA_MAX_AGE", str(24 * 3600)))

# reja -> narx (Stars), ochiq tonlar, daraja (yuqori = kuchliroq)
PLANS: Dict[str, Dict[str, Any]] = {
    "pro": {"price": int(os.getenv("PRICE_PRO", "499")), "tones": FREE_TONES, "rank": 1},
    "full": {"price": int(os.getenv("PRICE_FULL", "599")), "tones": ALL_TONES, "rank": 2},
}


def tones_for(tier: str) -> Tuple[str, ...]:
    return PLANS[tier]["tones"] if tier in PLANS else FREE_TONES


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

    # ---- Obunalar ----
    async def sub_record(self, uid: int, plan: str) -> Optional[Dict[str, Any]]:
        raw = await self.kv.get(f"sub:{uid}:{plan}")
        return json.loads(raw) if raw else None

    async def status(self, uid: Optional[int]) -> Dict[str, Any]:
        now = time.time()
        plans: Dict[str, Dict[str, Any]] = {}
        tier, tier_until = "free", None
        for name, cfg in PLANS.items():
            rec = await self.sub_record(uid, name) if uid else None
            until = float(rec["until"]) if rec else 0.0
            active = until > now
            plans[name] = {"price": cfg["price"], "active": active, "until": int(until) if active else None}
            if active and cfg["rank"] > PLANS.get(tier, {"rank": 0})["rank"]:
                tier, tier_until = name, int(until)
        top = PLANS.get(tier, {"rank": 0})["rank"]
        for name, cfg in PLANS.items():
            # shu darajada yoki undan yuqori obuna faol bo'lsa, sotib olib bo'lmaydi (ikki marta yechilmasin)
            plans[name]["can_buy"] = (not plans[name]["active"]) and cfg["rank"] > top
        return {"tier": tier, "until": tier_until, "tones": list(tones_for(tier)), "plans": plans,
                "is_pro": tier != "free", "server_time": int(now)}

    async def grant(self, uid: int, plan: str, charge_id: str, amount: int,
                    expires_at: Optional[int] = None, is_first: bool = True) -> Tuple[bool, float]:
        """To'lovni bir marta hisoblaydi. (yangi_berildi, tugash_vaqti) qaytaradi.
        expires_at: Telegram bergan obuna tugash vaqti (subscription_expiration_date), bo'lmasa hozir+30 kun."""
        async with self._lock:
            prior = await self.kv.get(f"charge:{charge_id}")
            if prior:
                return False, float(json.loads(prior).get("until", 0))
            now = time.time()
            exp = float(expires_at) if expires_at and expires_at > now else now + PRO_DAYS * 86400
            rec = await self.sub_record(uid, plan)
            alive = bool(rec) and float(rec["until"]) > now
            until = max(float(rec["until"]) if rec else 0.0, exp)
            new_rec = {"until": until, "last_charge": charge_id, "amount": amount, "updated": int(now),
                       "first_charge": rec["first_charge"] if (alive and not is_first and rec.get("first_charge")) else charge_id}
            await self.kv.set(f"sub:{uid}:{plan}", json.dumps(new_rec))
            await self.kv.set(f"charge:{charge_id}", json.dumps(
                {"uid": uid, "plan": plan, "amount": amount, "paid_at": int(now), "until": until}))
            logger.info("OBUNA: uid=%s reja=%s charge=%s amount=%s until=%s", uid, plan, charge_id, amount,
                        datetime.fromtimestamp(until, timezone.utc).isoformat())
            return True, until

    async def lower_subs_to_cancel(self, uid: int, plan: str) -> List[Dict[str, Any]]:
        """Yuqori rejaga o'tilganda (Pro -> Full) pastki rejaning takroriy yechilishini to'xtatish uchun yozuvlar."""
        out = []
        now = time.time()
        for name, cfg in PLANS.items():
            if cfg["rank"] < PLANS[plan]["rank"]:
                rec = await self.sub_record(uid, name)
                if rec and float(rec["until"]) > now and not rec.get("canceled"):
                    out.append({"plan": name, **rec})
        return out

    async def mark_canceled(self, uid: int, plan: str) -> None:
        rec = await self.sub_record(uid, plan)
        if rec:
            rec["canceled"] = True
            await self.kv.set(f"sub:{uid}:{plan}", json.dumps(rec))

    # ---- Bepul limit (har 30 kunda qayta tiklanadi) ----
    async def free_status(self, key: str) -> Dict[str, Any]:
        now = time.time()
        used = int(await self.kv.get(f"free:{key}") or 0)
        start = float(await self.kv.get(f"freestart:{key}") or 0)
        if start and now >= start + FREE_CYCLE_DAYS * 86400:   # sikl tugagan: limit qayta tiklanadi
            used, start = 0, 0.0
        return {"limit": FREE_LIMIT, "used": used, "left": max(0, FREE_LIMIT - used),
                "resets_at": int(start + FREE_CYCLE_DAYS * 86400) if (start and used) else None}

    async def reserve_free(self, key: str) -> bool:
        async with self._lock:
            now = time.time()
            used = int(await self.kv.get(f"free:{key}") or 0)
            start = float(await self.kv.get(f"freestart:{key}") or 0)
            if start and now >= start + FREE_CYCLE_DAYS * 86400:
                used, start = 0, 0.0
                await self.kv.set(f"free:{key}", "0")
                await self.kv.set(f"freestart:{key}", "0")
            if used >= FREE_LIMIT:
                return False
            if not start:                                       # sikl birinchi generatsiyada boshlanadi
                await self.kv.set(f"freestart:{key}", repr(now))
            await self.kv.incr(f"free:{key}", 1)
            return True

    async def refund_free(self, key: str) -> None:
        async with self._lock:
            if int(await self.kv.get(f"free:{key}") or 0) > 0:
                await self.kv.incr(f"free:{key}", -1)


def invoice_payload(plan: str, uid: int) -> str:
    return f"sub:{plan}:{uid}"


def parse_payload(payload: str) -> Optional[Tuple[str, int]]:
    """'sub:<reja>:<uid>' -> (reja, uid)"""
    try:
        prefix, plan, uid = payload.split(":", 2)
        if prefix == "sub" and plan in PLANS:
            return plan, int(uid)
    except (ValueError, AttributeError):
        pass
    return None
