# HookMaster AI — Telegram Mini App

TikTok/Reels uchun hook, 15 soniyalik script va CTA generatori (Telegram Mini App).

## Rejalar

| Reja | Narx | Nima ochiladi |
|------|------|---------------|
| Free | 0 | 5 ta generatsiya, har 30 kunda yangilanadi (regeneratsiya ham, yangi mavzu ham hisoblanadi). Faqat Viral va Funny tonlari |
| Pro | 499 Stars / 30 kun | Cheksiz generatsiya (hook, script, CTA). Faqat Viral va Funny tonlari |
| Full Access | 599 Stars / 30 kun | Cheksiz generatsiya va barcha 5 ta ton |

- To'lov: Telegram Stars (XTR), haqiqiy takroriy obuna (`subscription_period=2592000`). Telegram har 30 kunda o'zi qayta yechadi.
- Obuna muddati serverda, har bir Telegram ID uchun alohida saqlanadi. Ilovaga qayta kirish muddatni yangilamaydi.
- Kimlik faqat Telegram `initData` imzosidan olinadi (HMAC). Tonlar va limit serverda tekshiriladi.
- Pro dan Full ga o'tilganda eski Pro obunasi avtomatik bekor qilinadi.
- Foydalanuvchi obunani Telegramda bekor qiladi: Settings → My Stars → Subscriptions.

## Render Environment

| O'zgaruvchi | Izoh |
|-------------|------|
| `BOT_TOKEN` | Majburiy. Faqat Render Environment'da saqlang, repoga yozmang |
| `WEBAPP_URL` | Ilova manzili (https://hook-master-tma-ai.onrender.com) |
| AI kalitlari | main.py dagi provayderlar uchun |
| `UPSTASH_REDIS_REST_URL`, `UPSTASH_REDIS_REST_TOKEN` | Tavsiya etiladi: to'lov yozuvlari redeploy'da o'chmasligi uchun |
| `PRICE_PRO`, `PRICE_FULL` | Ixtiyoriy, standart 499 / 599 |
| `FREE_LIMIT`, `FREE_CYCLE_DAYS` | Ixtiyoriy, standart 5 / 30 |
| `USE_POLLING=1` | Ixtiyoriy: webhook o'rniga polling |

Upstash o'rnatilmasa, SQLite fayl ishlatiladi, Render bepul diskida u har deploy'da o'chadi.

## Webhook

Bot webhook orqali ishlaydi (`/telegram/webhook/<secret>`), shuning uchun Render uxlab qolsa ham to'lovlar yo'qolmaydi. Ishga tushganda logda "Telegram webhook o'rnatildi" chiqishi kerak.

## Testlar

Birinchi haqiqiy to'lovni o'zingiz sinab ko'ring (`/paysupport` va `/terms` buyruqlari mavjud).
