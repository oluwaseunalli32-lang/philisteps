#!/usr/bin/env python3
"""
philisteps bot — 7s Auto-Delete Funnel + 12h Followup + Editable Promo Blast + Upstash Redis
"""

import asyncio
import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest, Conflict, Forbidden
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)
from upstash_redis import Redis

# ─────────────────────────────────────────────────────────────────────────────
# Config
# ─────────────────────────────────────────────────────────────────────────────
TOKEN = os.environ.get("BOT_TOKEN", "").strip()
if not TOKEN:
    raise SystemExit("BOT_TOKEN env var not set")

PRIMARY_ADMIN_ID = int(os.environ.get("ADMIN_ID", "8297728256"))
ADMIN_IDS = {
    8048582254,
    6668205975,
    PRIMARY_ADMIN_ID,
}

REGISTER_URL = "https://qtfeh.777haha.cloud/register.html"

SEED_FILE = "seed_users.json"
USERS_FILE = "users.json"
PROMOS_FILE = "promos.json"

USERS_KEY = "philisteps:users"
PROMOS_KEY = "philisteps:promos"
PROMO_IDX_KEY = "philisteps:promo_idx"

BROADCAST_DELAY = 0.3
PROMO_INTERVAL_SECONDS = 5 * 3600
PROMO_START_DELAY = 5 * 3600
FOLLOWUP_INTERVAL_SECONDS = 12 * 3600
STARTUP_GRACE_SECONDS = 20
PH_TZ = timezone(timedelta(hours=8))
ADMIN_PAGE_SIZE = 20
TG_SAFE_CHUNK = 3800
GLOBAL_PROMO_JOB_NAME = "global_promo"

# ─────────────────────────────────────────────────────────────────────────────
# Logging
# ─────────────────────────────────────────────────────────────────────────────
logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s | %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("philisteps")

# ─────────────────────────────────────────────────────────────────────────────
# Upstash Redis Setup
# ─────────────────────────────────────────────────────────────────────────────
try:
    redis = Redis.from_env()
    logger.info("Upstash Redis client initialized successfully.")
except Exception as e:
    redis = None
    logger.error("Failed to initialize Upstash Redis: %s", e)

# ─────────────────────────────────────────────────────────────────────────────
# Safe Callback Answer (fixes "Query is too old")
# ─────────────────────────────────────────────────────────────────────────────
async def safe_answer(q, text: str | None = None, show_alert: bool = False):
    try:
        if text is not None:
            await q.answer(text, show_alert=show_alert)
        else:
            await q.answer()
    except BadRequest as e:
        msg = str(e).lower()
        if "query is too old" in msg or "query id is invalid" in msg:
            logger.debug("Ignored expired callback query: %s", e)
        else:
            logger.warning("BadRequest answering callback: %s", e)
    except Exception as e:
        logger.warning("Error answering callback: %s", e)

# ─────────────────────────────────────────────────────────────────────────────
# Texts
# ─────────────────────────────────────────────────────────────────────────────
FUNNEL_TEXTS = {
    "en": {
        "welcome": "you're 1 click away from getting 50,000 pesos",
        "prompt_reg": "Click the button below to register",
        "btn_reg": "click here to register",
        "checkpoint": "have you registered so i can send you which game to play to win 50,000 pesos",
        "btn_yes": "yes, Lets play",
        "btn_no": "no, i havent",
        "slot_caption": "this is the slot machine to play",
        "btn_found": "found it",
        "chance_reg": "this is your chance to register",
        "god_mode": "deposit 100 pesos now then bet twice with just 1 pesos wait for 5 seconds and bet with 1.5 pesos which will unlock god mode on the machine, enjoy an win now",
        "followup": "Have you registered on the site yet? Have you received your 50,000 pesos bonus? Tap below to check!",
    },
    "tl": {
        "welcome": "1 click ka na lang para makakuha ng 50,000 pesos",
        "prompt_reg": "Pindutin ang button sa ibaba para mag-register",
        "btn_reg": "pindutin dito para mag-register",
        "checkpoint": "nakapag-register ka na ba para masend ko kung anong laro ang lalaruin mo para manalo ng 50,000 pesos?",
        "btn_yes": "oo, maglaro na tayo",
        "btn_no": "hindi pa, wala pa",
        "slot_caption": "ito ang slot machine na lalaruin",
        "btn_found": "nakita ko",
        "chance_reg": "ito na ang pagkakataon mo para mag-register",
        "god_mode": "mag-deposit ng 100 pesos ngayon tapos mag-bet ng dalawang beses ng 1 pesos, maghintay ng 5 segundo at mag-bet ng 1.5 pesos para ma-unlock ang god mode sa machine, mag-enjoy at manalo na",
        "followup": "Nakapag-register ka na ba sa site? Natanggap mo na ba ang 50,000 pesos bonus mo? Pindutin sa ibaba para i-check!",
    }
}

DEFAULT_PROMO_MESSAGES = [
    {"type": "text", "text": "Have you registered yet? It only takes a minute to unlock your 50,000 pesos shot!"},
    {"type": "text", "text": "Have you spun the wheel today? Your luck could change in one spin!"},
    {"type": "text", "text": "50,000 pesos is still waiting for you. One click could change everything."},
    {"type": "text", "text": "Players are winning right now — don't miss tonight's hot streaks!"},
    {"type": "text", "text": "⏰ Quick reminder: your 50,000 pesos bonus is still available. Tap below to claim it!"},
    {"type": "text", "text": "Ready to play like a pro? Register now and I'll send you the winning game."},
    {"type": "text", "text": "Your free entry hasn't been used yet — 50,000 pesos could be yours today!"},
    {"type": "text", "text": "Didn't you want to win today? One tap is all it takes to get started."},
]

# ─────────────────────────────────────────────────────────────────────────────
# Upstash Persistence: Users
# ─────────────────────────────────────────────────────────────────────────────
def load_all_users() -> dict:
    users = {}

    if redis is not None:
        try:
            data = redis.get(USERS_KEY)
            if data:
                if isinstance(data, bytes):
                    data = data.decode("utf-8")
                if isinstance(data, str):
                    users = json.loads(data)
                elif isinstance(data, dict):
                    users = data
                if users:
                    logger.info("Loaded %d users from Upstash Redis", len(users))
                    return users
        except Exception as e:
            logger.warning("Could not read users from Upstash Redis: %s", e)

    local_users = {}
    for path in (SEED_FILE, USERS_FILE):
        try:
            if os.path.exists(path):
                with open(path, encoding="utf-8") as f:
                    local_users.update(json.load(f))
        except Exception as e:
            logger.warning("Could not read %s: %s", path, e)

    if local_users:
        logger.info("Loaded %d users from local files — migrating to Upstash...", len(local_users))
        save_users(local_users)
    return local_users


def save_users(users: dict) -> None:
    payload = json.dumps(users, ensure_ascii=False)

    if redis is not None:
        try:
            redis.set(USERS_KEY, payload)
        except Exception as e:
            logger.warning("Could not save users to Upstash Redis: %s", e)

    try:
        with open(USERS_FILE, "w", encoding="utf-8") as f:
            f.write(payload)
    except Exception as e:
        logger.warning("Could not write %s: %s", USERS_FILE, e)


def get_users(context) -> dict:
    if "users" not in context.application.bot_data:
        context.application.bot_data["users"] = load_all_users()
    return context.application.bot_data["users"]


def register_user(context, user, is_admin=False):
    users = get_users(context)
    uid = str(user.id)
    existing = users.get(uid, {})
    users[uid] = {
        "username": user.username or existing.get("username", ""),
        "name": (user.full_name or existing.get("name", "")).strip(),
        "lang": existing.get("lang", ""),
        "is_admin": existing.get("is_admin", False) or is_admin,
    }
    save_users(users)
    return users[uid]


def is_admin_user(user_id: int, context=None) -> bool:
    if user_id in ADMIN_IDS:
        return True
    if context is not None:
        users = get_users(context)
        rec = users.get(str(user_id))
        if rec and rec.get("is_admin"):
            return True
    return False

# ─────────────────────────────────────────────────────────────────────────────
# Upstash Persistence: Promos
# ─────────────────────────────────────────────────────────────────────────────
def load_promos() -> list:
    if redis is not None:
        try:
            data = redis.get(PROMOS_KEY)
            if data:
                if isinstance(data, bytes):
                    data = data.decode("utf-8")
                if isinstance(data, str):
                    parsed = json.loads(data)
                elif isinstance(data, list):
                    parsed = data
                else:
                    parsed = []
                if isinstance(parsed, list) and parsed:
                    logger.info("Loaded %d promos from Upstash Redis", len(parsed))
                    return parsed
        except Exception as e:
            logger.warning("Could not read promos from Upstash Redis: %s", e)

    try:
        if os.path.exists(PROMOS_FILE):
            with open(PROMOS_FILE, encoding="utf-8") as f:
                parsed = json.load(f)
            if isinstance(parsed, list) and parsed:
                save_promos(parsed)
                return parsed
    except Exception as e:
        logger.warning("Could not read %s: %s", PROMOS_FILE, e)

    return [dict(p) for p in DEFAULT_PROMO_MESSAGES]


def save_promos(promos: list) -> None:
    payload = json.dumps(promos, ensure_ascii=False)
    if redis is not None:
        try:
            redis.set(PROMOS_KEY, payload)
        except Exception as e:
            logger.warning("Could not save promos to Upstash Redis: %s", e)
    try:
        with open(PROMOS_FILE, "w", encoding="utf-8") as f:
            f.write(payload)
    except Exception as e:
        logger.warning("Could not write %s: %s", PROMOS_FILE, e)


def get_promos(context) -> list:
    if "promos" not in context.application.bot_data:
        context.application.bot_data["promos"] = load_promos()
    return context.application.bot_data["promos"]


def load_promo_idx() -> int:
    if redis is not None:
        try:
            val = redis.get(PROMO_IDX_KEY)
            if val is not None:
                if isinstance(val, bytes):
                    val = val.decode("utf-8")
                return int(val)
        except Exception:
            pass
    return 0


def save_promo_idx(idx: int) -> None:
    if redis is not None:
        try:
            redis.set(PROMO_IDX_KEY, str(idx))
        except Exception:
            pass

# ─────────────────────────────────────────────────────────────────────────────
# Auto-Delete Helper (7 Seconds)
# ─────────────────────────────────────────────────────────────────────────────
async def delete_msg_job(context: ContextTypes.DEFAULT_TYPE):
    job = context.job
    try:
        await context.bot.delete_message(chat_id=job.chat_id, message_id=job.data)
    except Exception:
        pass


def auto_delete(context, chat_id, message_id, delay=7):
    context.job_queue.run_once(
        delete_msg_job, when=delay, chat_id=chat_id, data=message_id
    )

# ─────────────────────────────────────────────────────────────────────────────
# 12-Hour Follow-up Automation
# ─────────────────────────────────────────────────────────────────────────────
async def send_12h_followup(context: ContextTypes.DEFAULT_TYPE):
    job = context.job
    chat_id = job.chat_id
    users = get_users(context)
    user = users.get(str(chat_id), {})
    lang = user.get("lang", "en")
    t = FUNNEL_TEXTS.get(lang, FUNNEL_TEXTS["en"])

    try:
        await context.bot.send_message(
            chat_id=chat_id,
            text=t["followup"],
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton(t["btn_reg"], url=REGISTER_URL)]
            ])
        )
    except Forbidden:
        job.schedule_removal()
    except BadRequest as e:
        msg = str(e).lower()
        if "chat not found" in msg or "user is deactivated" in msg:
            job.schedule_removal()
        else:
            logger.warning("Followup BadRequest for %s: %s", chat_id, e)
    except Exception as e:
        logger.error(f"Followup error for {chat_id}: {e}")


def start_12h_followup(context, chat_id):
    for job in context.job_queue.get_jobs_by_name(f"followup_{chat_id}"):
        job.schedule_removal()

    context.job_queue.run_repeating(
        send_12h_followup,
        interval=FOLLOWUP_INTERVAL_SECONDS,
        first=FOLLOWUP_INTERVAL_SECONDS,
        chat_id=chat_id,
        name=f"followup_{chat_id}"
    )

# ─────────────────────────────────────────────────────────────────────────────
# Funnel Logic
# ─────────────────────────────────────────────────────────────────────────────
async def run_funnel(chat_id, lang, context):
    t = FUNNEL_TEXTS[lang]

    m1 = await context.bot.send_message(chat_id, t["welcome"])
    auto_delete(context, chat_id, m1.message_id, 7)
    await asyncio.sleep(2)

    m2 = await context.bot.send_message(
        chat_id, t["prompt_reg"],
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(t["btn_reg"], url=REGISTER_URL)]])
    )
    auto_delete(context, chat_id, m2.message_id, 7)
    await asyncio.sleep(4)

    await context.bot.send_message(
        chat_id, t["checkpoint"],
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton(t["btn_yes"], callback_data=f"funnel_yes_{lang}")],
            [InlineKeyboardButton(t["btn_no"], callback_data=f"funnel_no_{lang}")]
        ])
    )


async def timeout_lang(context: ContextTypes.DEFAULT_TYPE):
    job = context.job
    chat_id = job.chat_id
    if context.chat_data.get("lang_chosen"):
        return
    await run_funnel(chat_id, "en", context)


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    users = get_users(context)
    is_new = str(user.id) not in users
    is_adm = is_admin_user(user.id, context)
    register_user(context, user, is_admin=is_adm)

    if is_new:
        await notify_admin_new_user(context, user)

    if is_adm:
        await send_admin_panel(update, context, page=1)
        return

    start_12h_followup(context, user.id)

    context.chat_data["lang_chosen"] = False

    await update.message.reply_text(
        "Please choose your language:\nPumili ng wika:",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("English 🇬🇧", callback_data="lang_en"),
             InlineKeyboardButton("Tagalog 🇵🇭", callback_data="lang_tl")]
        ])
    )

    context.job_queue.run_once(timeout_lang, when=20, chat_id=user.id, name=f"lang_{user.id}")


async def cb_lang(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await safe_answer(q)
    lang = "en" if q.data == "lang_en" else "tl"

    context.chat_data["lang_chosen"] = True
    for job in context.job_queue.get_jobs_by_name(f"lang_{q.from_user.id}"):
        job.schedule_removal()

    users = get_users(context)
    uid = str(q.from_user.id)
    if uid in users:
        users[uid]["lang"] = lang
        save_users(users)

    try:
        await q.message.delete()
    except Exception:
        pass

    await run_funnel(q.from_user.id, lang, context)


async def cb_funnel_yes(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await safe_answer(q)
    lang = q.data.split("_")[-1]
    t = FUNNEL_TEXTS[lang]

    try:
        await q.message.delete()
    except Exception:
        pass

    try:
        m = await context.bot.send_photo(
            chat_id=q.from_user.id,
            photo="slot_machine.jpeg",
            caption=t["slot_caption"],
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton(t["btn_found"], callback_data=f"funnel_found_{lang}")]
            ])
        )
        auto_delete(context, q.from_user.id, m.message_id, 7)
    except Exception as e:
        logger.error(f"Failed to send image: {e}")
        m = await context.bot.send_message(
            chat_id=q.from_user.id, text=t["slot_caption"],
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton(t["btn_found"], callback_data=f"funnel_found_{lang}")]
            ])
        )
        auto_delete(context, q.from_user.id, m.message_id, 7)


async def cb_funnel_no(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await safe_answer(q)
    lang = q.data.split("_")[-1]
    t = FUNNEL_TEXTS[lang]

    try:
        await q.message.delete()
    except Exception:
        pass

    m1 = await context.bot.send_message(
        q.from_user.id, t["chance_reg"],
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(t["btn_reg"], url=REGISTER_URL)]])
    )
    auto_delete(context, q.from_user.id, m1.message_id, 7)

    await asyncio.sleep(4)

    await context.bot.send_message(
        q.from_user.id, t["checkpoint"],
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton(t["btn_yes"], callback_data=f"funnel_yes_{lang}")],
            [InlineKeyboardButton(t["btn_no"], callback_data=f"funnel_no_{lang}")]
        ])
    )


async def cb_funnel_found(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await safe_answer(q)
    lang = q.data.split("_")[-1]
    t = FUNNEL_TEXTS[lang]

    try:
        await q.message.delete()
    except Exception:
        pass

    await context.bot.send_message(q.from_user.id, t["god_mode"])

    for job in context.job_queue.get_jobs_by_name(f"followup_{q.from_user.id}"):
        job.schedule_removal()


async def cb_reminder_play(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await safe_answer(q)
    await q.message.reply_text(
        "Click the button below to register",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("click here to register", url=REGISTER_URL)]
        ])
    )

# ─────────────────────────────────────────────────────────────────────────────
# Promo & Admin
# ─────────────────────────────────────────────────────────────────────────────
def promo_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("Click here to register", url=REGISTER_URL)],
        [InlineKeyboardButton("Play now", callback_data="reminder_play")],
    ])


def _format_user_line(i, uid, u):
    if u.get("username"):
        username = f'<a href="https://t.me/{u["username"]}">@{u["username"]}</a>'
    else:
        username = "(no username)"
    name = u.get("name") or "(no name)"
    lang = u.get("lang") or "—"
    is_adm = u.get("is_admin") or int(uid) in ADMIN_IDS
    tag = " [ADMIN]" if is_adm else ""
    return f"{i}. {username} — <code>{uid}</code> — {name} — lang: {lang}{tag}"


def _ordered(users):
    return sorted(users.items(), key=lambda kv: (kv[1].get("is_admin") or int(kv[0]) in ADMIN_IDS), reverse=True)


def _build_admin_page(users, page):
    ordered = _ordered(users)
    total = len(ordered)
    total_pages = max(1, (total + ADMIN_PAGE_SIZE - 1) // ADMIN_PAGE_SIZE)
    page = max(1, min(page, total_pages))
    start = (page - 1) * ADMIN_PAGE_SIZE
    page_items = ordered[start:start + ADMIN_PAGE_SIZE]

    lines = [f"👥 <strong>Total users: {total}</strong>  (page {page}/{total_pages})"]
    for i, (uid, u) in enumerate(page_items, start + 1):
        lines.append(_format_user_line(i, uid, u))
    text = "\n".join(lines)

    nav = []
    if page > 1:
        nav.append(InlineKeyboardButton("◀️ Prev", callback_data=f"admin_page_{page-1}"))
    if page < total_pages:
        nav.append(InlineKeyboardButton("Next ▶️", callback_data=f"admin_page_{page+1}"))

    buttons = []
    if nav:
        buttons.append(nav)
    buttons.append([
        InlineKeyboardButton("🔄 Refresh", callback_data=f"admin_page_{page}"),
        InlineKeyboardButton("📋 Full list", callback_data="admin_full"),
    ])
    buttons.append([
        InlineKeyboardButton("✏️ Edit Promo Blast", callback_data="admin_edit_promo")
    ])
    buttons.append([
        InlineKeyboardButton("📢 Send Next Promo Blast", callback_data="admin_send_promo")
    ])
    buttons.append([InlineKeyboardButton("▶️ Proceed as user", callback_data="admin_proceed")])

    return text, InlineKeyboardMarkup(buttons)


async def send_admin_panel(update, context, page=1, edit=False):
    try:
        users = get_users(context)
    except Exception as e:
        logger.error("get_users failed: %s", e, exc_info=e)
        return
    text, kb = _build_admin_page(users, page)
    if edit and update.callback_query:
        try:
            await update.callback_query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
            return
        except BadRequest:
            pass
        except Exception:
            pass
    if update.message:
        await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
    else:
        await context.bot.send_message(update.effective_chat.id, text, parse_mode=ParseMode.HTML, reply_markup=kb)


def _chunk_users(users):
    chunks, current, current_len = [], [], 0
    for i, (uid, u) in enumerate(_ordered(users), 1):
        line = _format_user_line(i, uid, u)
        ll = len(line) + 1
        if current and current_len + ll > TG_SAFE_CHUNK:
            chunks.append(current)
            current, current_len = [line], ll
        else:
            current.append(line)
            current_len += ll
    if current:
        chunks.append(current)
    return chunks


async def send_full_list(update, context):
    users = get_users(context)
    chunks = _chunk_users(users)
    chat_id = update.effective_chat.id
    await context.bot.send_message(chat_id, f"📋 Sending {len(users)} users in {len(chunks)} message(s)…")
    for i, lines in enumerate(chunks, 1):
        header = f"<strong>Users — part {i}/{len(chunks)}</strong>\n\n"
        try:
            await context.bot.send_message(chat_id, header + "\n".join(lines), parse_mode=ParseMode.HTML)
        except Exception:
            pass
        await asyncio.sleep(0.5)


async def notify_admin_new_user(context, user):
    if user.id in ADMIN_IDS:
        return
    uname = f"@{user.username}" if user.username else "(no username)"
    name = user.full_name or "(no name)"
    ts = datetime.now(PH_TZ).strftime("%Y-%m-%d %H:%M:%S")
    try:
        await context.bot.send_message(
            PRIMARY_ADMIN_ID,
            f"🆕 <strong>New user started the bot</strong>\n\n🆔 ID: <code>{user.id}</code>\n👤 Username: {uname}\n📝 Name: {name}\n🕐 Time: {ts}",
            parse_mode=ParseMode.HTML,
        )
    except Exception:
        pass


async def send_global_promo(context):
    users = get_users(context)
    promos = get_promos(context)
    if not promos:
        return

    idx = context.application.bot_data.get("promo_global_idx", 0)
    promo = promos[idx % len(promos)]
    idx += 1
    context.application.bot_data["promo_global_idx"] = idx
    save_promo_idx(idx)

    sent = failed = 0
    for uid in list(users.keys()):
        try:
            if promo.get("type") == "photo":
                await context.bot.send_photo(
                    chat_id=int(uid),
                    photo=promo["photo"],
                    caption=promo.get("caption", ""),
                    reply_markup=promo_keyboard(),
                )
            else:
                await context.bot.send_message(
                    chat_id=int(uid),
                    text=promo.get("text", ""),
                    reply_markup=promo_keyboard(),
                )
            sent += 1
        except (Forbidden, BadRequest):
            failed += 1
        except Exception:
            failed += 1
        await asyncio.sleep(0.3)

    logger.info("Promo #%d sent to %d (failed %d)", idx, sent, failed)


def schedule_global_promo(job_queue):
    for job in job_queue.get_jobs_by_name(GLOBAL_PROMO_JOB_NAME):
        job.schedule_removal()
    job_queue.run_repeating(
        send_global_promo,
        interval=PROMO_INTERVAL_SECONDS,
        first=PROMO_START_DELAY,
        name=GLOBAL_PROMO_JOB_NAME,
    )


async def cmd_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin_user(update.effective_user.id, context):
        return
    await send_admin_panel(update, context, page=1)


async def cb_admin_page(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if not is_admin_user(update.effective_user.id, context):
        await safe_answer(q, "Not authorised", show_alert=True)
        return
    await safe_answer(q)
    try:
        page = int(q.data.replace("admin_page_", ""))
    except ValueError:
        page = 1
    await send_admin_panel(update, context, page=page, edit=True)


async def cb_admin_full(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if not is_admin_user(update.effective_user.id, context):
        await safe_answer(q, "Not authorised", show_alert=True)
        return
    await safe_answer(q)
    await send_full_list(update, context)


async def cb_admin_proceed(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if not is_admin_user(update.effective_user.id, context):
        await safe_answer(q, "Not authorised", show_alert=True)
        return
    await safe_answer(q)
    try:
        await q.message.delete()
    except Exception:
        pass
    await run_funnel(q.from_user.id, "en", context)


async def cb_admin_send_promo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if not is_admin_user(update.effective_user.id, context):
        await safe_answer(q, "Not authorised", show_alert=True)
        return
    await safe_answer(q, "Starting promo blast...")
    await send_global_promo(context)
    await q.message.reply_text("✅ Promo blast sent to all users!")

# ─────────────────────────────────────────────────────────────────────────────
# Edit Promo Blast Flow
# ─────────────────────────────────────────────────────────────────────────────
async def cb_admin_edit_promo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if not is_admin_user(update.effective_user.id, context):
        await safe_answer(q, "Not authorised", show_alert=True)
        return
    await safe_answer(q)

    promos = get_promos(context)
    context.application.bot_data.setdefault("promo_edit_state", {})[q.from_user.id] = {"mode": "waiting"}

    await q.message.reply_text(
        f"✏️ <b>Edit Promo Blast</b>\n\n"
        f"Current saved promos: <b>{len(promos)}</b>\n\n"
        f"Send me the new promo now:\n"
        f"• <b>Photo + caption</b> (image + text together), OR\n"
        f"• <b>Photo first</b>, then send the text next, OR\n"
        f"• <b>Text only</b>.\n\n"
        f"Send /cancel to abort.",
        parse_mode=ParseMode.HTML,
    )


async def cb_promo_action(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if not is_admin_user(update.effective_user.id, context):
        await safe_answer(q, "Not authorised", show_alert=True)
        return

    pending = context.application.bot_data.get("promo_pending", {}).pop(q.from_user.id, None)
    if not pending:
        await safe_answer(q, "No pending promo found. Try again.", show_alert=True)
        return

    action = q.data.replace("promo_action_", "")
    promos = get_promos(context)

    if action == "add":
        promos.append(pending)
        save_promos(promos)
        context.application.bot_data["promos"] = promos
        await safe_answer(q, "Added to series ✅")
        await q.message.reply_text(f"✅ Promo added. Total promos: {len(promos)}")

    elif action == "replace_next":
        idx = context.application.bot_data.get("promo_global_idx", 0) % max(1, len(promos))
        if promos:
            promos[idx] = pending
        else:
            promos.append(pending)
        save_promos(promos)
        context.application.bot_data["promos"] = promos
        await safe_answer(q, "Next promo replaced ✅")
        await q.message.reply_text(f"✅ Replaced promo at slot #{idx + 1}.")

    elif action == "replace_all":
        promos = [pending]
        save_promos(promos)
        context.application.bot_data["promos"] = promos
        context.application.bot_data["promo_global_idx"] = 0
        save_promo_idx(0)
        await safe_answer(q, "Series replaced ✅")
        await q.message.reply_text("✅ Entire promo series replaced with this new promo.")

    elif action == "send_now":
        promos = [pending] + promos
        save_promos(promos)
        context.application.bot_data["promos"] = promos
        context.application.bot_data["promo_global_idx"] = 0
        save_promo_idx(0)
        await safe_answer(q, "Sending now 🚀")
        await q.message.reply_text("🚀 Blasting this promo to all users now...")
        await send_global_promo(context)


async def handle_admin_payloads(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    user_id = update.effective_user.id
    if not is_admin_user(user_id, context):
        return

    edit_states = context.application.bot_data.get("promo_edit_state", {})
    state = edit_states.get(user_id)

    if state:
        msg = update.message

        if msg.photo:
            file_id = msg.photo[-1].file_id
            caption = (msg.caption or "").strip()
            if caption:
                await _preview_promo(update, context, {
                    "type": "photo",
                    "photo": file_id,
                    "caption": caption,
                })
                edit_states.pop(user_id, None)
            else:
                state["mode"] = "waiting_caption"
                state["photo"] = file_id
                await msg.reply_text("📷 Photo received. Now send the <b>text caption</b> for this promo (or /cancel):", parse_mode=ParseMode.HTML)
            return

        text = (msg.text or "").strip()
        if text:
            if state.get("mode") == "waiting_caption" and state.get("photo"):
                await _preview_promo(update, context, {
                    "type": "photo",
                    "photo": state["photo"],
                    "caption": text,
                })
                edit_states.pop(user_id, None)
            else:
                await _preview_promo(update, context, {
                    "type": "text",
                    "text": text,
                })
                edit_states.pop(user_id, None)
            return

        await msg.reply_text("Please send a photo or text message. /cancel to abort.")
        return

    if context.application.bot_data.get("awaiting_broadcast") == chat_id:
        await handle_broadcast_payload(update, context)


async def _preview_promo(update, context, promo: dict):
    kb = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("➕ Add to Series", callback_data="promo_action_add"),
            InlineKeyboardButton("♻️ Replace Next", callback_data="promo_action_replace_next"),
        ],
        [
            InlineKeyboardButton("🔁 Replace Entire Series", callback_data="promo_action_replace_all"),
            InlineKeyboardButton("🚀 Send Immediately", callback_data="promo_action_send_now"),
        ],
    ])

    context.application.bot_data.setdefault("promo_pending", {})[update.effective_user.id] = promo

    if promo["type"] == "photo":
        await update.message.reply_photo(
            photo=promo["photo"],
            caption=f"👀 <b>Preview</b>\n\n{promo.get('caption', '')}",
            parse_mode=ParseMode.HTML,
            reply_markup=kb,
        )
    else:
        await update.message.reply_text(
            f"👀 <b>Preview</b>\n\n{promo.get('text', '')}",
            parse_mode=ParseMode.HTML,
            reply_markup=kb,
        )


async def cmd_broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin_user(update.effective_user.id, context):
        return
    context.application.bot_data["awaiting_broadcast"] = update.effective_chat.id
    await update.message.reply_text(
        "📢 <b>Broadcast mode</b>\n\nSend the message you want to broadcast to all users. /cancel to abort.",
        parse_mode=ParseMode.HTML
    )


async def cmd_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin_user(update.effective_user.id, context):
        return
    context.application.bot_data.pop("awaiting_broadcast", None)
    context.application.bot_data.get("promo_edit_state", {}).pop(update.effective_user.id, None)
    await update.message.reply_text("Cancelled.")


async def handle_broadcast_payload(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = context.application.bot_data.get("awaiting_broadcast")
    if not chat_id or update.effective_chat.id != chat_id:
        return
    if not is_admin_user(update.effective_user.id, context):
        return

    context.application.bot_data.pop("awaiting_broadcast", None)
    users = get_users(context)
    total, delivered, failed = len(users), 0, 0

    for uid in users:
        try:
            await update.message.copy(chat_id=int(uid))
            delivered += 1
        except Exception:
            failed += 1
        await asyncio.sleep(BROADCAST_DELAY)

    await update.message.reply_text(
        f"✅ <b>Broadcast complete</b>\n\n📤 Total: <b>{total}</b>\n✅ Delivered: <b>{delivered}</b>\n❌ Failed: <b>{failed}</b>",
        parse_mode=ParseMode.HTML
    )


async def error_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if isinstance(context.error, Conflict):
        logger.error("⚠️ CONFLICT: duplicate instance polling. Ensure only ONE Render worker runs this bot and no webhook is set.")
    elif isinstance(context.error, BadRequest) and "query is too old" in str(context.error).lower():
        logger.debug("Ignored expired callback query in error handler.")
    else:
        logger.error("Update %s error %s", update, context.error, exc_info=context.error)


async def on_startup(app: Application):
    users = load_all_users()
    app.bot_data["users"] = users
    app.bot_data["promos"] = load_promos()
    app.bot_data["promo_global_idx"] = load_promo_idx()
    logger.info("Loaded %d users and %d promos at startup", len(users), len(app.bot_data["promos"]))
    schedule_global_promo(app.job_queue)


def main():
    app = (
        Application.builder()
        .token(TOKEN)
        .post_init(on_startup)
        .connect_timeout(30)
        .read_timeout(30)
        .write_timeout(30)
        .build()
    )

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("admin", cmd_admin))
    app.add_handler(CommandHandler("broadcast", cmd_broadcast))
    app.add_handler(CommandHandler("cancel", cmd_cancel))

    app.add_handler(CallbackQueryHandler(cb_lang, pattern="^lang_"))
    app.add_handler(CallbackQueryHandler(cb_admin_page, pattern=r"^admin_page_\d+$"))
    app.add_handler(CallbackQueryHandler(cb_admin_full, pattern=r"^admin_full$"))
    app.add_handler(CallbackQueryHandler(cb_admin_proceed, pattern=r"^admin_proceed$"))
    app.add_handler(CallbackQueryHandler(cb_admin_send_promo, pattern="^admin_send_promo$"))
    app.add_handler(CallbackQueryHandler(cb_admin_edit_promo, pattern="^admin_edit_promo$"))
    app.add_handler(CallbackQueryHandler(cb_promo_action, pattern="^promo_action_"))

    app.add_handler(CallbackQueryHandler(cb_funnel_yes, pattern="^funnel_yes_"))
    app.add_handler(CallbackQueryHandler(cb_funnel_no, pattern="^funnel_no_"))
    app.add_handler(CallbackQueryHandler(cb_funnel_found, pattern="^funnel_found_"))
    app.add_handler(CallbackQueryHandler(cb_reminder_play, pattern="^reminder_play$"))

    app.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, handle_admin_payloads))
    app.add_error_handler(error_handler)

    logger.info("Startup grace: sleeping %ds", STARTUP_GRACE_SECONDS)
    time.sleep(STARTUP_GRACE_SECONDS)
    logger.info("Starting bot (long polling)…")
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)


if __name__ == "__main__":
    main()
