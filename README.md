# Hook-Master-TMA-AI

AI hook & 15-second script generator for TikTok / Reels, as a Telegram Mini App (FastAPI + aiogram).

## Pro plan (Telegram Stars)
* **599 ⭐ = 30 days** of unlimited scripts. One free generation per Telegram user.
* Each user's 30 days are stored **on the server per Telegram ID**; reopening the app never renews it.
  Paying while Pro is active is allowed only in the last 3 days; the new 30 days are added after the current expiry.
* Pro is granted only after Telegram confirms the payment (`pre_checkout_query` → `successful_payment`); each
  `telegram_payment_charge_id` is counted once.
* Bot commands required by Telegram for payments: `/paysupport`, `/terms`.

## Environment variables (Render → Environment)
| Name | Required | Notes |
|---|---|---|
| `BOT_TOKEN` | yes | from @BotFather (never commit it) |
| `WEBAPP_URL` | yes | e.g. `https://hook-master-tma-ai.onrender.com` |
| AI keys | yes | at least one of `OPENAI_API_KEY`, `GROQ_API_KEY`, `GEMINI_API_KEY`, `MISTRAL_API_KEY`, `COHERE_API_KEY` |
| `UPSTASH_REDIS_REST_URL`, `UPSTASH_REDIS_REST_TOKEN` | strongly recommended | durable storage for payments (free tier at upstash.com). Without it a SQLite file is used, which Render's free disk **erases on every deploy/restart** |
| `STARS_PRICE` | no | default `599` |
| `PRO_DAYS` | no | default `30` |
| `FREE_LAUNCH_END` | no | ISO time when the free Early Access ended, default `2026-12-25T23:59:59+05:00`; empty = no free period |

Run locally: `pip install -r requirements.txt && BOT_TOKEN=... uvicorn main:app --reload`
