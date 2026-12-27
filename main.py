"""
HookMaster AI - FastAPI Backend + Telegram Mini App
5 ta AI provayder (OpenAI -> Groq -> Gemini -> Mistral -> Cohere) + takrorlanishga qarshi tizim.
"""

import asyncio
import hashlib
import hmac
import json
import logging
import os
import random
import re
import time
from datetime import datetime, timezone
from collections import OrderedDict, defaultdict, deque
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Set, Tuple

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from openai import AsyncOpenAI, BadRequestError

import payments as pay
from pydantic import BaseModel, Field, field_validator

# Telegram Bot (aiogram)
from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import Command
from aiogram.types import WebAppInfo, InlineKeyboardMarkup, InlineKeyboardButton

# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("hookmaster")

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
WEBAPP_URL = os.getenv("WEBAPP_URL", "https://hook-master-tma-ai.onrender.com").strip()

RATE_LIMIT_PER_MIN = int(os.getenv("RATE_LIMIT_PER_MIN", "15"))
ALLOWED_ORIGINS = [o.strip() for o in os.getenv("ALLOWED_ORIGINS", "*").split(",") if o.strip()]

PER_CALL_TIMEOUT = float(os.getenv("AI_CALL_TIMEOUT", "25"))   # bitta AI so'rovi uchun (soniya)
TOTAL_BUDGET = float(os.getenv("AI_TOTAL_BUDGET", "55"))       # barcha urinishlar uchun (soniya)
MAX_TOKENS = int(os.getenv("AI_MAX_TOKENS", "2500"))
TEMPERATURE = float(os.getenv("AI_TEMPERATURE", "0.95"))

# O'chirilgan (shutdown) modellar. Render Environment'da eski nom qolib ketgan bo'lsa ham o'tkazib yuboriladi.
DEAD_MODELS = {
    "llama3-70b-8192", "llama3-8b-8192", "llama-3.3-70b-versatile", "llama-3.1-8b-instant",
    "gemini-1.5-flash", "gemini-1.5-pro", "gemini-pro", "gemini-2.0-flash", "gemini-2.0-flash-lite",
}


def _models(env_name: str, default: str) -> List[str]:
    """Env'dagi modellar ro'yxati (vergul bilan ajratilgan). Navbat bilan sinab ko'riladi."""
    raw = os.getenv(env_name, "") or default
    models = [m.strip() for m in raw.split(",") if m.strip()]
    alive = [m for m in models if m not in DEAD_MODELS]
    for m in models:
        if m in DEAD_MODELS:
            logger.warning("%s: '%s' modeli o'chirilgan, o'tkazib yuborildi. Environment'ni yangilang.", env_name, m)
    return alive or [m.strip() for m in default.split(",") if m.strip()]


OPENAI_MODELS = _models("OPENAI_MODEL", "gpt-6-luna,gpt-4o-mini")
GROQ_MODELS = _models("GROQ_MODEL", "openai/gpt-oss-120b,openai/gpt-oss-20b")
GEMINI_MODELS = _models("GEMINI_MODEL", "gemini-3.8-flash,gemini-3.6-flash")
MISTRAL_MODELS = _models("MISTRAL_MODEL", "mistral-small-latest")
COHERE_MODELS = _models("COHERE_MODEL", "command-a-03-2025,command-r-plus-08-2024")

TONE_GUIDES: Dict[str, str] = {
    "viral": "Highly shareable, curiosity-gap driven, pattern-interrupting, scroll-stopping.",
    "funny": "Playful, relatable humor, memes, exaggerated reactions, light self-roasting.",
    "educational": "Clear, authoritative, value-packed, numbered tips or frameworks.",
    "controversial": "Bold hot takes that spark debate, challenge common beliefs (never hateful or harmful).",
    "energy": "Fast, loud, hype-driven, exclamation-heavy, urgent and motivating.",
}
TONE_ALIASES = {"high-energy": "energy", "high energy": "energy", "highenergy": "energy"}

CREATIVE_ANGLES: List[str] = [
    "Focus on a contrarian angle: challenge a common myth or popular advice in this niche.",
    "Focus on a specific, relatable mistake almost everyone makes without realizing it.",
    "Focus on a 'hidden secret' or insider shortcut that saves time or money immediately.",
    "Focus on a dramatic 'Before vs. After' transformation or unexpected personal story.",
    "Focus on high urgency and FOMO (Fear Of Missing Out) - why acting right now matters.",
    "Focus on a shocking statistic, counter-intuitive fact, or bold experiment result.",
    "Focus on a step-by-step micro-framework that feels effortless to apply today.",
    "Focus on calling out one very specific type of viewer by naming who they are (never say 'stop scrolling').",
    "Focus on a confession: something the creator used to believe or do wrong in this niche.",
    "Focus on a comparison between two things people confuse, and which one actually wins.",
    "Focus on a tiny daily habit that compounds into a big result over 30 days.",
    "Focus on what beginners overcomplicate and the 10-second fix for it.",
    "Focus on a behind-the-scenes truth that insiders in this niche rarely admit.",
    "Focus on a bold prediction about where this niche is heading next.",
]

HOOK1_STYLES = [
    "a bold contrarian claim", "a curiosity gap that withholds the payoff",
    "a confession that sounds risky to admit", "a blunt one-line verdict",
    "a myth stated as if it were obvious, then flipped",
]
HOOK2_STYLES = [
    "a direct callout of one specific type of viewer", "a painfully relatable micro-moment",
    "the first line of a mini story that starts mid-action", "a 'you' sentence that names a hidden frustration",
    "a quoted line someone in this niche would actually say out loud",
]
HOOK3_STYLES = [
    "a shocking specific number", "a pattern-interrupt question",
    "an actionable promise with a tiny time limit", "a challenge the viewer can test today",
    "an absurd-but-true comparison",
]

# --------------------------------------------------------------------------
# Telegram Bot Setup
# --------------------------------------------------------------------------
bot: Optional[Bot] = None
if BOT_TOKEN:
    try:
        bot = Bot(token=BOT_TOKEN)
    except Exception as e:  # noqa: BLE001 - noto'g'ri token butun serverni yiqitmasligi kerak
        logger.error("BOT_TOKEN noto'g'ri, bot o'chirildi (sayt ishlayveradi): %s", e)
dp = Dispatcher()


@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🚀 Launch HookMaster AI",
                    web_app=WebAppInfo(url=WEBAPP_URL),
                )
            ]
        ]
    )
    tail = (f"Har 30 kunda {pay.FREE_LIMIT} ta bepul generatsiya (Viral va Funny). "
            f"Pro — {pay.PLANS['pro']['price']} ⭐, Full Access — {pay.PLANS['full']['price']} ⭐ / oy ⚡")
    await message.answer(
        "👋 Salom! *HookMaster AI* ilovasiga xush kelibsiz.\n\n"
        "TikTok va Instagram Reels uchun viral hook hamda ssenariylarni 5 soniyada yarating! " + tail,
        reply_markup=keyboard,
        parse_mode="Markdown",
    )


# --------------------------------------------------------------------------
# Telegram Stars obunalari (pre_checkout -> successful_payment, har 30 kunda Telegram o'zi qayta yechadi)
# --------------------------------------------------------------------------
ledger: Optional[pay.Ledger] = None
_http: Optional[httpx.AsyncClient] = None
WEBHOOK_SECRET = hashlib.sha256(("hookmaster-webhook:" + BOT_TOKEN).encode()).hexdigest()[:40] if BOT_TOKEN else ""
PLAN_TITLES = {"pro": "Pro", "full": "Full Access"}


async def tg_api(method: str, **params: Any) -> Any:
    """Telegram Bot API (aiogram versiyasiga bog'liq bo'lmasligi uchun to'g'ridan-to'g'ri). Token xatolarda chiqmaydi."""
    if _http is None or not BOT_TOKEN:
        raise RuntimeError("Telegram API tayyor emas")
    try:
        r = await _http.post(f"https://api.telegram.org/bot{BOT_TOKEN}/{method}", json=params, timeout=15.0)
        data = r.json()
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"{method}: {type(e).__name__}") from None
    if not data.get("ok"):
        raise RuntimeError(f"{method}: {data.get('description', 'xato')}")
    return data["result"]


@dp.pre_checkout_query()
async def on_pre_checkout(q: types.PreCheckoutQuery):
    """Telegram to'lovni yakunlashdan oldin 10 soniya ichida javob kutadi."""
    parsed = pay.parse_payload(q.invoice_payload)
    problem = None
    if parsed is None or parsed[1] != q.from_user.id:
        problem = "Buyurtma noto'g'ri. Iltimos, ilovadan qayta urinib ko'ring."
    elif q.currency != "XTR" or q.total_amount != pay.PLANS[parsed[0]]["price"]:
        problem = "Narx o'zgargan. Iltimos, ilovani yangilab qayta urinib ko'ring."
    elif ledger is None:
        problem = "Xizmat hozir tayyor emas. Birozdan keyin urinib ko'ring."
    # Eslatma: "obuna allaqachon faol" tekshiruvi faqat hisob-faktura yaratishda (/api/create-stars-invoice),
    # chunki takroriy yechishlar ham shu yo'ldan o'tishi mumkin va ularni rad etib bo'lmaydi.
    try:
        if problem:
            await q.answer(ok=False, error_message=problem)
        else:
            await q.answer(ok=True)
    except Exception as e:  # noqa: BLE001
        logger.error("pre_checkout javobi yuborilmadi: %r", e)


@dp.message(F.successful_payment)
async def on_successful_payment(message: types.Message):
    sp = message.successful_payment
    parsed = pay.parse_payload(sp.invoice_payload)
    charge = sp.telegram_payment_charge_id
    if parsed is None or parsed[1] != message.from_user.id or sp.currency != "XTR" or ledger is None:
        logger.error("KUTILMAGAN TO'LOV (qo'lda tekshiring!): from=%s payload=%r cur=%s amount=%s charge=%s",
                     message.from_user.id, sp.invoice_payload, sp.currency, sp.total_amount, charge)
        return
    plan, uid = parsed
    if sp.total_amount != pay.PLANS[plan]["price"]:
        # Pul olingan: obuna narxi keyin o'zgargan bo'lishi mumkin (eski obunachilar eski narxda yangilanadi). Rad etmaymiz.
        logger.warning("To'lov summasi joriy narxdan farq qiladi: uid=%s plan=%s amount=%s charge=%s",
                       uid, plan, sp.total_amount, charge)
    expires = getattr(sp, "subscription_expiration_date", None)
    is_recurring = bool(getattr(sp, "is_recurring", False))
    is_first = bool(getattr(sp, "is_first_recurring", False)) or not is_recurring
    last: Optional[Exception] = None
    for attempt in range(4):   # saqlashdagi vaqtinchalik xatoga qarshi qayta urinish
        try:
            fresh, until = await ledger.grant(uid, plan, charge, sp.total_amount,
                                              expires_at=int(expires) if expires else None, is_first=is_first)
            break
        except Exception as e:  # noqa: BLE001
            last = e
            await asyncio.sleep(1.5 * (attempt + 1))
    else:
        logger.critical("TO'LOV QABUL QILINDI, LEKIN OBUNA BERILMADI! uid=%s plan=%s charge=%s amount=%s xato=%r",
                        uid, plan, charge, sp.total_amount, last)
        await message.answer("⚠️ To'lov qabul qilindi, lekin obuna faollashishida xatolik bo'ldi. "
                             f"/paysupport ga yozing va shu raqamni yuboring: {charge}")
        return
    if not fresh:
        return
    # Pro -> Full Access'ga o'tilganda eski (pastki) obunaning keyingi yechilishini to'xtatamiz: ikki marta pul yechilmasin
    try:
        for old in await ledger.lower_subs_to_cancel(uid, plan):
            done = False
            for cid in dict.fromkeys([old.get("first_charge"), old.get("last_charge")]):
                if not cid:
                    continue
                try:
                    await tg_api("editUserStarSubscription", user_id=uid, telegram_payment_charge_id=cid, is_canceled=True)
                    done = True
                    break
                except Exception as e:  # noqa: BLE001
                    logger.warning("Eski obunani bekor qilib bo'lmadi (uid=%s reja=%s charge=%s): %s", uid, old["plan"], cid, e)
            if done:
                await ledger.mark_canceled(uid, old["plan"])
            else:
                logger.error("ESKI OBUNA BEKOR QILINMADI (qo'lda tekshiring): uid=%s reja=%s", uid, old["plan"])
    except Exception as e:  # noqa: BLE001
        logger.error("Pastki obunani bekor qilish xatosi: %r", e)
    when = datetime.fromtimestamp(until, timezone.utc).strftime("%Y-%m-%d %H:%M")
    title = PLAN_TITLES[plan]
    if is_recurring and not is_first:
        text = f"🔄 {title} obunangiz avtomatik yangilandi. Yangi tugash vaqti: {when} UTC."
    else:
        text = (f"✅ To'lov qabul qilindi! {title} obunasi faollashdi (30 kun, keyingi yechish/tugash: {when} UTC). "
                "Ilovaga qaytib foydalaning 🚀")
    try:
        await message.answer(text)
    except Exception as e:  # noqa: BLE001
        logger.warning("Tasdiqlash xabari yuborilmadi: %r", e)


@dp.message(Command("paysupport"))
async def cmd_paysupport(message: types.Message):
    await message.answer("💬 To'lov bo'yicha savol yoki muammo bo'lsa, shu botga to'lov vaqti va "
                         "Telegram to'lov raqami bilan yozing. Xato yoki takroriy to'lov tasdiqlansa, "
                         "Stars qaytariladi.")


@dp.message(Command("terms"))
async def cmd_terms(message: types.Message):
    await message.answer(
        f"📄 Obunalar (har 30 kunda Telegram Stars bilan avtomatik yangilanadi):\n"
        f"• Pro — {pay.PLANS['pro']['price']} ⭐: cheksiz generatsiya, Viral va Funny tonlari\n"
        f"• Full Access — {pay.PLANS['full']['price']} ⭐: cheksiz generatsiya, barcha 5 ta ton\n"
        f"Bepul: har 30 kunda {pay.FREE_LIMIT} ta generatsiya (Viral va Funny).\n"
        "Obunani istalgan vaqt Telegram'da bekor qilishingiz mumkin (Sozlamalar → Mening Stars → Obunalar). "
        "Bekor qilsangiz ham, to'langan muddat tugaguncha foydalanasiz.")


# --------------------------------------------------------------------------
# Schemas
# --------------------------------------------------------------------------
class GenerateRequest(BaseModel):
    topic: str = Field(..., min_length=2, max_length=100)
    tone: str = Field("viral")

    @field_validator("topic")
    @classmethod
    def clean_topic(cls, v: str) -> str:
        v = " ".join(v.split())
        if len(v) < 2:
            raise ValueError("Topic is too short.")
        return v

    @field_validator("tone")
    @classmethod
    def clean_tone(cls, v: str) -> str:
        key = v.strip().lower()
        key = TONE_ALIASES.get(key, key)
        if key not in TONE_GUIDES:
            raise ValueError(f"Tone must be one of: {', '.join(TONE_GUIDES)}")
        return key


class ScriptSegment(BaseModel):
    time: str
    visual: str
    audio: str


class GeneratedContent(BaseModel):
    hooks: List[str]
    script: List[ScriptSegment]
    cta: str
    cta_why: str = ""
    caption: str = ""
    hashtags: List[str] = []

    @field_validator("hooks")
    @classmethod
    def exactly_three_hooks(cls, v: List[str]) -> List[str]:
        v = [h.strip() for h in v if h and h.strip()]
        if len(v) < 3:
            raise ValueError("Need 3 hooks")
        return v[:3]

    @field_validator("script")
    @classmethod
    def script_not_empty(cls, v: List[ScriptSegment]) -> List[ScriptSegment]:
        if len(v) < 3:
            raise ValueError("Script too short")
        return v[:6]

    @field_validator("hashtags")
    @classmethod
    def clean_hashtags(cls, v: List[str]) -> List[str]:
        tags = []
        for t in v:
            t = t.strip().replace(" ", "")
            if not t:
                continue
            tags.append(t if t.startswith("#") else f"#{t}")
        return tags[:10]


class GenerateResponse(GeneratedContent):
    topic: str
    tone: str
    model: str


# --------------------------------------------------------------------------
# Anti-repetition memory (xotirada; server qayta ishga tushsa tozalanadi)
# --------------------------------------------------------------------------
SIMILARITY_LIMIT = 0.55      # shundan yuqori o'xshashlik = takror
MAX_SIMILAR_REROLLS = 2      # takror chiqsa, nechta marta qayta urinish

RECENT_HOOKS: Deque[Tuple[str, Set[str], str]] = deque(maxlen=300)   # (matn, so'zlar, boshlanishi)
RECENT_SCRIPTS: Deque[Set[str]] = deque(maxlen=150)
RECENT_BY_TOPIC: "OrderedDict[str, Deque[str]]" = OrderedDict()
MAX_TOPICS = 500


def _words(s: str) -> List[str]:
    return re.findall(r"\w+", s.lower())


def _tokens(s: str) -> Set[str]:
    return {w for w in _words(s) if len(w) > 2}


def _opening(s: str, n: int = 3) -> str:
    w = _words(s)
    return " ".join(w[:n]) if len(w) >= n else ""


def _jaccard(a: Set[str], b: Set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def repetition_score(content: GeneratedContent) -> float:
    """0..1. Katta son = avvalgi hook/ssenariylarga o'xshash."""
    score = 0.0
    hooks = content.hooks
    toks = [_tokens(h) for h in hooks]

    # 3 ta hook bir-biriga o'xshamasligi kerak
    for i in range(len(hooks)):
        for j in range(i + 1, len(hooks)):
            score = max(score, _jaccard(toks[i], toks[j]))
            oi, oj = _opening(hooks[i], 2), _opening(hooks[j], 2)
            if oi and oi == oj:
                score = max(score, 1.0)

    # avvalgi hooklar bilan taqqoslash
    for h, t in zip(hooks, toks):
        op = _opening(h, 3)
        for _old_text, old_toks, old_op in RECENT_HOOKS:
            if op and op == old_op:
                score = max(score, 1.0)
            score = max(score, _jaccard(t, old_toks))

    # ssenariy (ovozli matn) bilan taqqoslash
    audio = _tokens(" ".join(seg.audio for seg in content.script))
    for old in RECENT_SCRIPTS:
        score = max(score, _jaccard(audio, old))
    return score


def topic_key(topic: str) -> str:
    return " ".join(_words(topic))


def remember(topic: str, content: GeneratedContent) -> None:
    for h in content.hooks:
        RECENT_HOOKS.append((h, _tokens(h), _opening(h, 3)))
    RECENT_SCRIPTS.append(_tokens(" ".join(seg.audio for seg in content.script)))

    key = topic_key(topic)
    bucket = RECENT_BY_TOPIC.get(key)
    if bucket is None:
        bucket = deque(maxlen=12)
        RECENT_BY_TOPIC[key] = bucket
        while len(RECENT_BY_TOPIC) > MAX_TOPICS:
            RECENT_BY_TOPIC.popitem(last=False)
    else:
        RECENT_BY_TOPIC.move_to_end(key)
    bucket.extend(content.hooks)


# --------------------------------------------------------------------------
# Prompt & Helpers
# --------------------------------------------------------------------------
SYSTEM_PROMPT = """You are an elite, unorthodox viral content strategist for top TikTok and Reels creators.
CRITICAL RULE: NEVER use generic marketing templates like "This one [Topic] mistake...", "POV: you cracked...", "Stop scrolling...", "Nobody is talking about...", or "I tested 30 days of...".
Every single hook must use a completely unique sentence structure, unexpected psychological trigger, or raw conversational hook that sounds nothing like a standard marketing ad.

CRITICAL ANTI-REPETITION RULES:
1. Never use generic AI cliches (e.g., "In today's fast-paced world", "Game-changer", "Unlock your potential", "Here's the secret nobody tells you").
2. The 3 hooks MUST use 3 completely different psychological triggers and sentence structures. Follow the "Hook formulas" given in the request, one per hook, in order.
3. Follow the "Creative direction" given in the request. Never reuse, paraphrase or copy the structure of anything listed under "Already used recently".
4. Make every script feel fresh, punchy, natural to speak out loud, and tailored specifically to the topic. In the script, "visual" is what is on screen and "audio" is the exact words spoken.
5. The variation token is internal noise for diversity. Never print it or mention it.

Respond ONLY with valid JSON (no markdown, no code fences) matching this exact schema:
{
  "hooks": ["hook 1", "hook 2", "hook 3"],
  "script": [
    {"time": "0-3s", "visual": "...", "audio": "..."},
    {"time": "3-7s", "visual": "...", "audio": "..."},
    {"time": "7-12s", "visual": "...", "audio": "..."},
    {"time": "12-15s", "visual": "...", "audio": "..."}
  ],
  "cta": "...",
  "cta_why": "...",
  "caption": "...",
  "hashtags": ["#tag1", "#tag2", "#tag3", "#tag4", "#tag5"]
}"""


def build_user_prompt(topic: str, tone: str) -> str:
    angle = random.choice(CREATIVE_ANGLES)
    styles = [random.choice(HOOK1_STYLES), random.choice(HOOK2_STYLES), random.choice(HOOK3_STYLES)]
    token = f"{random.randint(100000, 999999)}-{int(time.time())}"

    avoid: List[str] = list(RECENT_BY_TOPIC.get(topic_key(topic), []))[-8:]
    global_pool = [h for h, _t, _o in RECENT_HOOKS]
    if global_pool:
        avoid += random.sample(global_pool, k=min(6, len(global_pool)))
    avoid = [a[:140] for a in dict.fromkeys(avoid)]

    banned_openings = list(dict.fromkeys(o for _h, _t, o in list(RECENT_HOOKS)[-20:] if o))[:10]

    lines = [
        f'Topic / niche: """{topic}"""',
        f"Tone: {tone} - {TONE_GUIDES[tone]}",
        f"Creative direction for this generation: {angle}",
        "Hook formulas (one per hook, in order):",
        f"  1. {styles[0]}",
        f"  2. {styles[1]}",
        f"  3. {styles[2]}",
        f"Variation token (internal, never print it): {token}",
    ]
    if avoid:
        lines.append("Already used recently - do NOT reuse, paraphrase or mimic the structure of any of these:")
        lines += [f"- {a}" for a in avoid]
    if banned_openings:
        lines.append("Do NOT begin any hook with these word sequences: " + "; ".join(f'"{o}"' for o in banned_openings))
    lines.append("Generate a completely fresh, non-repetitive JSON response now.")
    return "\n".join(lines)


def parse_json(raw: str) -> Dict[str, Any]:
    text = (raw or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE).strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            raise
        data = json.loads(text[start:end + 1])
    if not isinstance(data, dict):
        raise ValueError("AI javobi JSON obyekt emas")
    return data


def _status(e: Exception) -> Optional[int]:
    s = getattr(e, "status_code", None)
    if s is None:
        s = getattr(getattr(e, "response", None), "status_code", None)
    return s


def short_err(e: Exception) -> str:
    s = _status(e)
    return f"{type(e).__name__}{f' {s}' if s else ''}"


# --------------------------------------------------------------------------
# AI providers
# --------------------------------------------------------------------------
@dataclass
class Provider:
    name: str
    kind: str                       # "openai" (OpenAI-mos API) yoki "cohere"
    models: List[str]
    client: Any = None              # AsyncOpenAI
    api_key: str = ""
    token_param: str = "max_tokens"  # OpenAI/Groq: max_completion_tokens
    extra: Dict[str, Any] = field(default_factory=dict)


def build_providers(http: httpx.AsyncClient) -> List[Provider]:
    providers: List[Provider] = []

    def add_openai_compat(name: str, key_envs: List[str], base_url: Optional[str],
                          models: List[str], token_param: str) -> None:
        key = next((os.getenv(k, "").strip() for k in key_envs if os.getenv(k, "").strip()), "")
        if not key:
            return
        client = AsyncOpenAI(api_key=key, base_url=base_url, timeout=PER_CALL_TIMEOUT, max_retries=0)
        providers.append(Provider(name=name, kind="openai", models=models, client=client, token_param=token_param))

    add_openai_compat("OpenAI", ["OPENAI_API_KEY"], None, OPENAI_MODELS, "max_completion_tokens")
    add_openai_compat("Groq", ["GROQ_API_KEY"], "https://api.groq.com/openai/v1", GROQ_MODELS, "max_completion_tokens")
    add_openai_compat("Gemini", ["GEMINI_API_KEY", "GOOGLE_API_KEY"],
                      "https://generativelanguage.googleapis.com/v1beta/openai/", GEMINI_MODELS, "max_tokens")
    add_openai_compat("Mistral", ["MISTRAL_API_KEY"], "https://api.mistral.ai/v1", MISTRAL_MODELS, "max_tokens")

    cohere_key = os.getenv("COHERE_API_KEY", "").strip()
    if cohere_key:
        providers.append(Provider(name="Cohere", kind="cohere", models=COHERE_MODELS, api_key=cohere_key,
                                  extra={"http": http}))
    return providers


async def call_openai_compat(p: Provider, model: str, user_prompt: str,
                             system: str = SYSTEM_PROMPT, max_tokens: int = MAX_TOKENS) -> str:
    kwargs: Dict[str, Any] = {
        "model": model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user_prompt}],
        "response_format": {"type": "json_object"},
        "temperature": TEMPERATURE,
        p.token_param: max_tokens,
    }
    try:
        completion = await p.client.chat.completions.create(**kwargs)
    except BadRequestError:
        # Ba'zi yangi modellar temperature yoki JSON-rejimni qabul qilmaydi: ularsiz qayta urinamiz
        kwargs.pop("response_format", None)
        kwargs.pop("temperature", None)
        completion = await p.client.chat.completions.create(**kwargs)
    return completion.choices[0].message.content or ""


async def call_cohere(p: Provider, model: str, user_prompt: str,
                      system: str = SYSTEM_PROMPT, max_tokens: int = MAX_TOKENS) -> str:
    res = await p.extra["http"].post(
        "https://api.cohere.com/v2/chat",
        headers={"Authorization": f"Bearer {p.api_key}", "Content-Type": "application/json"},
        json={
            "model": model,
            "max_tokens": max_tokens,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user_prompt}],
            "response_format": {"type": "json_object"},
            "temperature": min(TEMPERATURE, 0.95),
        },
        timeout=PER_CALL_TIMEOUT,
    )
    res.raise_for_status()
    parts = res.json()["message"]["content"]
    for part in parts:
        if part.get("type", "text") == "text" and part.get("text"):
            return part["text"]
    raise ValueError("Cohere javobida matn topilmadi")


async def run_chain(app: FastAPI, topic: str, tone: str) -> Tuple[GeneratedContent, str, List[str]]:
    """Provayderlarni navbat bilan sinaydi. Takror chiqsa, yangi burchak bilan qayta so'raydi."""
    providers: List[Provider] = app.state.providers
    cooldown: Dict[str, float] = app.state.cooldown
    entries = [(p, m) for p in providers for m in p.models]
    now = time.monotonic()
    active = [(p, m) for p, m in entries if cooldown.get(f"{p.name}/{m}", 0) <= now]
    if active:
        entries = active

    deadline = now + TOTAL_BUDGET
    errors: List[str] = []
    best: Optional[Tuple[float, GeneratedContent, str]] = None
    rerolls = 0
    i = 0

    while i < len(entries) and time.monotonic() < deadline:
        p, model = entries[i]
        key = f"{p.name}/{model}"
        user_prompt = build_user_prompt(topic, tone)
        try:
            coro = call_cohere(p, model, user_prompt) if p.kind == "cohere" else call_openai_compat(p, model, user_prompt)
            raw = await asyncio.wait_for(coro, timeout=PER_CALL_TIMEOUT + 5)
            content = GeneratedContent.model_validate(parse_json(raw))
        except Exception as e:  # noqa: BLE001
            errors.append(f"{key}: {short_err(e)}")
            logger.warning("%s xatolik berdi: %s: %s", key, type(e).__name__, str(e)[:300])
            status = _status(e)
            if status in (401, 403, 404):
                cooldown[key] = time.monotonic() + 600   # kalit/model noto'g'ri: 10 daqiqa o'tkazib yuboramiz
            elif status == 429:
                cooldown[key] = time.monotonic() + 60
            i += 1
            continue

        label = f"{p.name} ({model})"
        score = repetition_score(content)
        if score < SIMILARITY_LIMIT:
            return content, label, errors

        logger.info("%s: javob avvalgilarga o'xshash (%.2f), qayta so'raymiz", key, score)
        if best is None or score < best[0]:
            best = (score, content, label)
        rerolls += 1
        if rerolls > MAX_SIMILAR_REROLLS:
            break   # shu entry'da qolib, yangi burchak bilan qayta urinamiz (i o'zgarmaydi)

    if best is not None:
        logger.warning("Yangi javob topilmadi, eng kam o'xshashi qaytarildi (%.2f)", best[0])
        return best[1], best[2], errors
    raise RuntimeError("; ".join(errors) or "javob olinmadi")


# --------------------------------------------------------------------------
# Lifespan & Clients Setup
# --------------------------------------------------------------------------
def _log_polling_done(task: "asyncio.Task[Any]") -> None:
    if task.cancelled():
        return
    exc = task.exception()
    if exc:
        logger.error("Telegram polling to'xtadi: %r", exc)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _http
    app.state.http = _http = httpx.AsyncClient()
    app.state.providers = build_providers(app.state.http)
    app.state.cooldown = {}

    global ledger
    ledger = pay.Ledger(pay.make_store(app.state.http))
    app.state.ledger = ledger
    if not BOT_TOKEN:
        logger.warning("BOT_TOKEN yo'q: to'lov va foydalanuvchini aniqlash ishlamaydi.")

    if app.state.providers:
        for p in app.state.providers:
            logger.info("AI provayder ulandi: %s -> %s", p.name, ", ".join(p.models))
    else:
        logger.error("HECH QANDAY AI API KALITI TOPILMADI! Render > Environment ga OPENAI_API_KEY / GROQ_API_KEY / "
                     "GEMINI_API_KEY / MISTRAL_API_KEY / COHERE_API_KEY dan kamida bittasini qo'shing.")

    # Telegram yangilanishlari: WEBHOOK (to'lovlar Render uxlab yotganda ham yetib keladi va serverni uyg'otadi).
    # USE_POLLING=1 bo'lsa yoki webhook o'rnatilmasa, polling ishlatiladi.
    polling_task = None
    if bot:
        use_webhook = WEBAPP_URL.startswith("https://") and os.getenv("USE_POLLING", "") not in ("1", "true", "yes")
        webhook_ok = False
        if use_webhook:
            try:
                await bot.set_webhook(url=f"{WEBAPP_URL.rstrip('/')}/telegram/webhook/{WEBHOOK_SECRET}",
                                      secret_token=WEBHOOK_SECRET,
                                      allowed_updates=["message", "pre_checkout_query"],
                                      drop_pending_updates=False)
                webhook_ok = True
                logger.info("Telegram webhook o'rnatildi.")
            except Exception as e:  # noqa: BLE001
                logger.error("Webhook o'rnatilmadi, polling'ga o'tamiz: %s", e)
        if not webhook_ok:
            try:
                await bot.delete_webhook(drop_pending_updates=False)  # kutilayotgan to'lov xabarlarini yo'qotmaslik uchun
            except Exception as e:  # noqa: BLE001
                logger.error("Telegram'ga ulanib bo'lmadi (BOT_TOKEN to'g'rimi?): %s", e)
            polling_task = asyncio.create_task(dp.start_polling(bot, handle_signals=False))
            polling_task.add_done_callback(_log_polling_done)
            logger.info("Telegram Bot polling ishga tushdi!")
    else:
        logger.warning("BOT_TOKEN berilmagan: bot ishlamaydi, faqat veb-ilova ishlaydi.")

    yield

    if polling_task:
        polling_task.cancel()
    if bot:
        await bot.session.close()
    for p in app.state.providers:
        if p.client:
            await p.client.close()
    await app.state.http.aclose()


app = FastAPI(title="HookMaster AI TMA", version="3.2.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# --------------------------------------------------------------------------
# Rate limiter
# --------------------------------------------------------------------------
_hits: Dict[str, Deque[float]] = defaultdict(deque)


def client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


ME_RATE_LIMIT_PER_MIN = int(os.getenv("ME_RATE_LIMIT_PER_MIN", "120"))


def check_rate_limit(ip: str, bucket: str = "gen", limit: Optional[int] = None) -> None:
    """Alohida chelaklar: /api/me va to'lov so'rovlari generatsiya limitini yemasin
    (to'lovdan keyin holatni tekshirish ketma-ket /api/me so'rovlari yuboradi)."""
    limit = RATE_LIMIT_PER_MIN if limit is None else limit
    now = time.monotonic()
    window = _hits[f"{bucket}:{ip}"]
    while window and now - window[0] > 60:
        window.popleft()
    if len(window) >= limit:
        retry_after = max(1, int(60 - (now - window[0])))
        raise HTTPException(status_code=429, detail="Too many requests.", headers={"Retry-After": str(retry_after)})
    window.append(now)


# --------------------------------------------------------------------------
# Endpoints
# --------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent


@app.get("/", response_class=HTMLResponse)
async def serve_tma():
    """Telegram Mini App (index.html) sahifasini ochib beradi"""
    for path in (BASE_DIR / "index.html", BASE_DIR / "static" / "index.html"):
        if path.exists():
            return HTMLResponse(path.read_text(encoding="utf-8"), headers={"Cache-Control": "no-cache"})
    return HTMLResponse("<h1>HookMaster AI TMA is running! (index.html topilmadi)</h1>")


@app.get("/health")
async def health(request: Request):
    """Sozlamalarni tekshirish uchun: qaysi AI'lar ulangan (kalitlar ko'rsatilmaydi)."""
    providers = getattr(request.app.state, "providers", [])
    led = getattr(request.app.state, "ledger", None)
    out: Dict[str, Any] = {
        "status": "ok",
        "bot_configured": bool(bot),
        "payments_ready": bool(bot and led),
        "storage": type(led.kv).__name__ if led else None,   # UpstashKV (tavsiya) yoki SqliteKV (redeploy'da o'chadi)
        "prices": {k: v["price"] for k, v in pay.PLANS.items()},
        "providers": [{"name": p.name, "models": p.models} for p in providers],
    }
    if bot:
        try:
            info = await tg_api("getWebhookInfo")   # URL (maxfiy yo'lni o'z ichiga oladi) ko'rsatilmaydi
            out["webhook"] = {"set": bool(info.get("url")), "pending": info.get("pending_update_count", 0),
                              "last_error": _scrub(str(info.get("last_error_message", "")), [BOT_TOKEN]) or None}
        except Exception as e:  # noqa: BLE001
            out["webhook"] = {"error": _scrub(str(e), [BOT_TOKEN])}
    return out


def _scrub(text: str, secrets: List[str]) -> str:
    """Xato matnidan kalitlarni olib tashlaydi."""
    for s in secrets:
        if s:
            text = text.replace(s, "***")
    return re.sub(r"[A-Za-z0-9_\-]{24,}", "***", text)[:220]


@app.get("/api/selftest")
async def selftest(request: Request):
    """Har bir AI (provayder/model) ni 1 ta kichik so'rov bilan sinaydi va natijani ko'rsatadi.
    Brauzerda oching: /api/selftest . Kalitlar ko'rsatilmaydi."""
    check_rate_limit(client_ip(request))
    providers: List[Provider] = request.app.state.providers
    if not providers:
        return {"ok": False, "problem": "Hech qanday AI API kaliti topilmadi (Render > Environment).", "results": []}

    async def probe(p: Provider, model: str) -> Dict[str, Any]:
        t0 = time.monotonic()
        secrets = [p.api_key] if p.api_key else []
        try:
            if p.kind == "cohere":
                raw = await asyncio.wait_for(
                    call_cohere(p, model, 'Reply with JSON {"ok": true}', "Reply with JSON only.", 200), 25)
            else:
                raw = await asyncio.wait_for(
                    call_openai_compat(p, model, 'Reply with JSON {"ok": true}', "Reply with JSON only.", 400), 25)
            parse_json(raw)
            return {"provider": p.name, "model": model, "status": "OK", "sec": round(time.monotonic() - t0, 1)}
        except Exception as e:  # noqa: BLE001
            return {"provider": p.name, "model": model, "status": "XATO", "code": _status(e),
                    "error": _scrub(f"{type(e).__name__}: {e}", secrets), "sec": round(time.monotonic() - t0, 1)}

    results = await asyncio.gather(*(probe(p, m) for p in providers for m in p.models))
    return {
        "ok": any(r["status"] == "OK" for r in results),
        "working": sorted({r["provider"] for r in results if r["status"] == "OK"}),
        "results": results,
    }


def identify(request: Request) -> Tuple[Optional[int], str]:
    """(telegram_id yoki None, hisoblagich kaliti). Kimlik faqat imzolangan initData'dan olinadi."""
    user = pay.verify_init_data(request.headers.get("x-tg-init-data", ""), BOT_TOKEN)
    if user:
        return user["id"], f"tg:{user['id']}"
    return None, "ip:" + hashlib.sha256(client_ip(request).encode()).hexdigest()[:20]


@app.post("/telegram/webhook/{secret}")
async def telegram_webhook(secret: str, request: Request):
    """Telegram yangilanishlari (xabarlar, pre_checkout, to'lovlar)."""
    if not bot or not WEBHOOK_SECRET or not hmac.compare_digest(secret.encode(), WEBHOOK_SECRET.encode()):
        raise HTTPException(status_code=404, detail="Not found")
    header = request.headers.get("x-telegram-bot-api-secret-token", "")
    if not hmac.compare_digest(header.encode(), WEBHOOK_SECRET.encode()):
        raise HTTPException(status_code=403, detail="Forbidden")
    data = await request.json()
    update = types.Update.model_validate(data, context={"bot": bot})
    try:
        await dp.feed_update(bot, update)
    except Exception:  # noqa: BLE001
        logger.exception("Webhook yangilanishini qayta ishlashda xatolik")
        msg = getattr(update, "message", None)
        if msg is not None and getattr(msg, "successful_payment", None):
            raise HTTPException(status_code=500, detail="retry")   # Telegram qayta yuboradi (grant takrorga chidamli)
    return {"ok": True}


@app.get("/api/me")
async def me(request: Request):
    """Ilova ochilganda: obuna, muddat, ochiq tonlar va bepul limit (hammasi serverdan)."""
    check_rate_limit(client_ip(request), "me", ME_RATE_LIMIT_PER_MIN)
    uid, key = identify(request)
    led: pay.Ledger = request.app.state.ledger
    st = await led.status(uid)
    return {
        **st,
        "authenticated": uid is not None,
        "free": await led.free_status(key),
        "free_tones": list(pay.FREE_TONES),
        "pro_days": pay.PRO_DAYS,
    }


class InvoiceRequest(BaseModel):
    plan: str


@app.post("/api/create-stars-invoice")
async def create_stars_invoice(body: InvoiceRequest, request: Request):
    """Telegram Stars (XTR) takroriy obuna havolasini yaratadi. Foydalanuvchi ID'si faqat initData'dan olinadi."""
    check_rate_limit(client_ip(request), "pay", 30)
    if not bot:
        raise HTTPException(status_code=503, detail="To'lov hozircha mavjud emas (BOT_TOKEN sozlanmagan).")
    plan = body.plan.strip().lower()
    if plan not in pay.PLANS:
        raise HTTPException(status_code=400, detail="Noma'lum reja.")
    uid, _key = identify(request)
    if uid is None:
        raise HTTPException(status_code=401, detail="Iltimos, ilovani Telegram ichida oching.")
    st = await request.app.state.ledger.status(uid)
    if not st["plans"][plan]["can_buy"]:
        raise HTTPException(status_code=409, detail="Bu obuna yoki undan yuqorisi allaqachon faol.")
    price = pay.PLANS[plan]["price"]
    logger.info("Invoice so'raldi: uid=%s reja=%s narx=%s", uid, plan, price)
    perks = ("unlimited hooks, scripts & CTAs, Viral and Funny tones" if plan == "pro"
             else "unlimited hooks, scripts & CTAs, all 5 tones")
    try:
        link = await tg_api(
            "createInvoiceLink",
            title=f"HookMaster {PLAN_TITLES[plan]}",
            description=f"Monthly subscription (renews every 30 days): {perks}.",
            payload=pay.invoice_payload(plan, uid),
            currency="XTR",
            prices=[{"label": f"{PLAN_TITLES[plan]} · 30 days", "amount": price}],
            subscription_period=pay.SUB_PERIOD_SECONDS,
        )
    except Exception as e:  # noqa: BLE001
        logger.error("Invoice yaratib bo'lmadi: %s", e)
        raise HTTPException(status_code=502, detail="Telegram to'lov havolasini yarata olmadi. Qayta urinib ko'ring.")
    logger.info("Invoice yaratildi: uid=%s reja=%s", uid, plan)
    return {"invoice_link": link, "price": price, "plan": plan}


@app.post("/api/generate", response_model=GenerateResponse)
async def generate(payload: GenerateRequest, request: Request):
    ip = client_ip(request)
    check_rate_limit(ip)

    if not request.app.state.providers:
        raise HTTPException(status_code=503, detail="AI API kalitlari sozlanmagan (Render > Environment).")

    led: pay.Ledger = request.app.state.ledger
    uid, key = identify(request)
    st = await led.status(uid)
    tier = st["tier"]

    # 1) Ton rejaga mos bo'lishi shart (bepul va Pro: Viral/Funny; Full Access: hammasi)
    if payload.tone not in pay.tones_for(tier):
        raise HTTPException(status_code=403, detail="tone_locked")

    # 2) Bepul foydalanuvchi: har 30 kunda FREE_LIMIT ta generatsiya (regeneratsiya ham hisoblanadi). Obunachilar: cheksiz.
    reserved = False
    if tier == "free":
        if not await led.reserve_free(key):
            raise HTTPException(status_code=402, detail="free_limit")
        reserved = True

    try:
        content, used_model_name, _errors = await run_chain(request.app, payload.topic, payload.tone)
    except Exception as e:  # noqa: BLE001
        if reserved:
            await led.refund_free(key)   # AI xato bergan bo'lsa bepul urinish yonmaydi
        logger.error("Barcha AI provayderlar xatolik berdi: %s", e)
        raise HTTPException(status_code=502, detail=f"Barcha AI serverlarida xatolik: {e}")

    remember(payload.topic, content)

    return GenerateResponse(
        **content.model_dump(),
        topic=payload.topic,
        tone=payload.tone,
        model=used_model_name,
    )


if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", 8000))
    uvicorn.run("main:app", host="0.0.0.0", port=port)
