"""
Job Hunt AI — Telegram Bot
مصر وإنجلترا | Gemini AI | DuckDuckGo Search | SQLite Tracker
"""

import os
import json
import sqlite3
import asyncio
import logging
import io
from datetime import datetime

import PyPDF2
from duckduckgo_search import DDGS
from google import genai

from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    BotCommand,
)
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
)

# ── Logging ───────────────────────────────────────────────────────────────────
logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(message)s",
    level=logging.INFO,
)
log = logging.getLogger(__name__)

# ── Config from env ───────────────────────────────────────────────────────────
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
GEMINI_API_KEY  = os.environ.get("GEMINI_API_KEY", "")
DB_PATH         = "jobs.db"

# ── DB setup ──────────────────────────────────────────────────────────────────
def init_db():
    con = sqlite3.connect(DB_PATH)
    cur = con.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS jobs (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id     INTEGER NOT NULL,
            title       TEXT,
            company     TEXT,
            location    TEXT,
            market      TEXT,
            match_score INTEGER,
            visa        INTEGER DEFAULT 0,
            url         TEXT,
            why         TEXT,
            status      TEXT DEFAULT 'saved',
            added_at    TEXT
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS profiles (
            user_id  INTEGER PRIMARY KEY,
            name     TEXT,
            field    TEXT,
            exp      TEXT,
            cv_text  TEXT,
            updated_at TEXT
        )
    """)
    con.commit()
    con.close()

def db():
    return sqlite3.connect(DB_PATH)

# ── Gemini helper ─────────────────────────────────────────────────────────────
MODELS = ["gemini-2.0-flash-lite", "gemini-2.0-flash", "gemini-1.5-flash-latest"]

def gemini(prompt: str) -> str:
    if not GEMINI_API_KEY:
        return "⚠️ GEMINI_API_KEY مش متعين. حط المفتاح في المتغيرات."
    client = genai.Client(api_key=GEMINI_API_KEY)
    last_err = None
    for model in MODELS:
        for attempt in range(3):
            try:
                resp = client.models.generate_content(model=model, contents=prompt)
                return resp.text.strip()
            except Exception as e:
                last_err = e
                if "429" in str(e) or "RESOURCE_EXHAUSTED" in str(e):
                    import time; time.sleep(20 * (attempt + 1))
                else:
                    raise
    raise last_err

# ── PDF helper ────────────────────────────────────────────────────────────────
def extract_pdf(data: bytes) -> str:
    reader = PyPDF2.PdfReader(io.BytesIO(data))
    return "\n".join(p.extract_text() or "" for p in reader.pages)

# ── Job search ────────────────────────────────────────────────────────────────
def search_jobs_raw(field: str, market: str, n: int = 6) -> list[dict]:
    queries = {
        "egypt": f"{field} jobs Cairo Egypt 2025 site:linkedin.com OR site:wuzzuf.net",
        "uk":    f"{field} jobs London UK visa sponsorship 2025 site:linkedin.com OR site:indeed.co.uk",
    }
    results = []
    with DDGS() as ddgs:
        for r in ddgs.text(queries[market], max_results=n, timelimit="m"):
            results.append({
                "title":   r.get("title", ""),
                "url":     r.get("href", ""),
                "snippet": r.get("body", "")[:200],
                "market":  market,
            })
    return results

def enrich_jobs(raw: list[dict], field: str, cv_snippet: str) -> list[dict]:
    snippets = "\n".join(
        f"- {r['title']} | {r['market'].upper()} | {r['url']}\n  {r['snippet']}"
        for r in raw[:10]
    )
    prompt = f"""بناءً على نتايج البحث التالية، قيّم كل وظيفة وأرجع JSON array فقط بدون أي نص تاني:

نتايج البحث:
{snippets}

المرشح: {field}
السيفي (مختصر): {cv_snippet[:400]}

أرجع array JSON:
[
  {{
    "title": "اسم الوظيفة",
    "company": "اسم الشركة",
    "location": "المدينة والدولة",
    "market": "egypt أو uk",
    "match": رقم من 50 لـ 98,
    "visa": true أو false,
    "url": "الرابط",
    "why": "جملة واحدة ليه مناسبة"
  }}
]
JSON فقط، بدون markdown."""
    try:
        raw_txt = gemini(prompt)
        raw_txt = raw_txt.replace("```json","").replace("```","").strip()
        return json.loads(raw_txt)
    except Exception:
        return [
            {"title": r["title"], "company": "", "location": r["market"],
             "market": r["market"], "match": 70, "visa": r["market"] == "uk",
             "url": r["url"], "why": r["snippet"][:80]}
            for r in raw
        ]

# ── Keyboard builders ─────────────────────────────────────────────────────────
def job_keyboard(job_db_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅ قدّمت",    callback_data=f"status|{job_db_id}|applied"),
            InlineKeyboardButton("🎤 انترفيو",  callback_data=f"status|{job_db_id}|interview"),
            InlineKeyboardButton("🏆 عرض وصل", callback_data=f"status|{job_db_id}|offer"),
        ],
        [
            InlineKeyboardButton("❌ مرفوض",   callback_data=f"status|{job_db_id}|rejected"),
            InlineKeyboardButton("🗑 احذف",    callback_data=f"delete|{job_db_id}"),
        ],
    ])

def main_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔍 دور على وظايف",    callback_data="menu|search")],
        [InlineKeyboardButton("📊 التراكر بتاعي",    callback_data="menu|tracker")],
        [InlineKeyboardButton("🏢 شركات الفيزا UK",  callback_data="menu|visa")],
        [InlineKeyboardButton("📄 تحليل السيفي",     callback_data="menu|analyze")],
    ])

# ── Format job message ─────────────────────────────────────────────────────────
def fmt_job(j: dict) -> str:
    visa = "✈️ Visa ✓" if j.get("visa") else ""
    flag = "🇪🇬" if j.get("market") == "egypt" else "🇬🇧"
    bar_full  = round(j.get("match", 70) / 10)
    bar_empty = 10 - bar_full
    bar = "█" * bar_full + "░" * bar_empty
    return (
        f"{flag} *{j.get('title','')}*\n"
        f"🏢 {j.get('company','')} — {j.get('location','')}\n"
        f"🎯 `{bar}` {j.get('match',70)}%  {visa}\n"
        f"💡 _{j.get('why','')}_\n"
        f"🔗 [افتح الوظيفة]({j.get('url','')})"
    )

# ══════════════════════════════════════════════════════════════════════════════
# HANDLERS
# ══════════════════════════════════════════════════════════════════════════════

async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    name = update.effective_user.first_name or "صديقي"
    await update.message.reply_text(
        f"أهلاً *{name}* 👋\n\n"
        "أنا بوت بحث الوظايف بالـ AI 🤖\n"
        "بساعدك تلاقي أحسن وظيفة في *مصر وإنجلترا* وأتابع معاك رحلة التقديم.\n\n"
        "ابدأ بـ:\n"
        "• `/setup` — سجّل بياناتك وتخصصك\n"
        "• أو ابعتلي ملف PDF السيفي مباشرة\n\n"
        "اختار من القايمة 👇",
        parse_mode="Markdown",
        reply_markup=main_menu(),
    )

async def cmd_help(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "📖 *الأوامر المتاحة:*\n\n"
        "/start — القايمة الرئيسية\n"
        "/setup — أدخل بياناتك\n"
        "/search — ابحث عن وظايف\n"
        "/tracker — اتفرج على تقديماتك\n"
        "/visa — شركات UK بتعمل فيزا\n"
        "/analyze — حلّل سيفيك\n"
        "/export — حمّل تراكرك CSV\n\n"
        "أو ابعت ملف PDF السيفي في أي وقت 📎",
        parse_mode="Markdown",
    )

async def cmd_setup(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    ctx.user_data["awaiting"] = "setup_name"
    await update.message.reply_text(
        "👤 *إعداد البروفايل*\n\nاكتب اسمك الكامل:",
        parse_mode="Markdown",
    )

async def cmd_search(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    with db() as con:
        row = con.execute("SELECT field, cv_text FROM profiles WHERE user_id=?", (uid,)).fetchone()
    if not row or not row[0]:
        await update.message.reply_text(
            "⚠️ محتاج تسجّل تخصصك الأول.\nاستخدم /setup",
        )
        return
    field, cv_text = row
    ctx.user_data["search_field"] = field
    ctx.user_data["cv_text"] = cv_text or ""
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🇪🇬 مصر",           callback_data="search|egypt")],
        [InlineKeyboardButton("🇬🇧 إنجلترا",        callback_data="search|uk")],
        [InlineKeyboardButton("🌍 الاتنين",          callback_data="search|both")],
    ])
    await update.message.reply_text(
        f"🔍 هدور على وظايف *{field}*\nاختار السوق:",
        parse_mode="Markdown",
        reply_markup=kb,
    )

async def cmd_tracker(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    with db() as con:
        rows = con.execute(
            "SELECT id, title, company, status, market FROM jobs WHERE user_id=? ORDER BY added_at DESC",
            (uid,)
        ).fetchall()
    if not rows:
        await update.message.reply_text("📭 التراكر فاضي. ابحث عن وظايف وحفظهم!")
        return

    status_map = {
        "saved": "📌 محفوظة", "applied": "✅ قدّمت",
        "interview": "🎤 انترفيو", "offer": "🏆 عرض", "rejected": "❌ مرفوض",
    }
    counts = {}
    lines = []
    for row in rows:
        jid, title, company, status, market = row
        counts[status] = counts.get(status, 0) + 1
        flag = "🇪🇬" if market == "egypt" else "🇬🇧"
        st_label = status_map.get(status, status)
        lines.append(f"{flag} {st_label} — *{title}* @ {company}")

    summary = (
        f"📊 *التراكر بتاعك*\n"
        f"📌 محفوظة: {counts.get('saved',0)} | "
        f"✅ قدّمت: {counts.get('applied',0)} | "
        f"🎤 انترفيو: {counts.get('interview',0)} | "
        f"🏆 عرض: {counts.get('offer',0)}\n\n"
        + "\n".join(lines[:20])
    )
    await update.message.reply_text(summary, parse_mode="Markdown")

async def cmd_visa(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    with db() as con:
        row = con.execute("SELECT field FROM profiles WHERE user_id=?", (uid,)).fetchone()
    field = row[0] if row and row[0] else "Technology"

    msg = await update.message.reply_text("🔍 بدور على شركات UK بتعمل فيزا...")
    prompt = f"""اعمل قائمة بـ 15 شركة حقيقية في إنجلترا بتعمل Skilled Worker Visa Sponsorship لمجال {field}.
لكل شركة: الاسم، المدينة، حجم الشركة، نوع الوظايف، ورابط صفحة الوظايف.
اكتب بالعربي بأسلوب واضح ومنظم."""
    result = gemini(prompt)
    await msg.edit_text(
        f"🏢 *شركات UK — Visa Sponsorship*\n*المجال: {field}*\n\n{result}",
        parse_mode="Markdown",
    )

async def cmd_analyze(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    ctx.user_data["awaiting"] = "cv_text_manual"
    await update.message.reply_text(
        "📄 ابعتلي نص السيفي بتاعك (copy/paste) أو ارفع ملف PDF مباشرة 📎"
    )

async def cmd_export(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    with db() as con:
        rows = con.execute(
            "SELECT title, company, location, market, match_score, visa, status, added_at, url FROM jobs WHERE user_id=?",
            (uid,)
        ).fetchall()
    if not rows:
        await update.message.reply_text("📭 مفيش بيانات للتصدير.")
        return
    lines = ["الوظيفة,الشركة,المكان,السوق,Match%,Visa,الحالة,تاريخ الإضافة,الرابط"]
    for r in rows:
        lines.append(",".join(str(x or "") for x in r))
    csv_bytes = "\n".join(lines).encode("utf-8-sig")
    await update.message.reply_document(
        document=io.BytesIO(csv_bytes),
        filename=f"job_tracker_{datetime.now().strftime('%Y%m%d')}.csv",
        caption="📊 تراكر وظايفك — CSV",
    )

# ── PDF & text message handler ────────────────────────────────────────────────
async def handle_document(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    doc = update.message.document
    if not doc.file_name.lower().endswith(".pdf"):
        await update.message.reply_text("⚠️ بعتلي ملف PDF فقط.")
        return
    msg = await update.message.reply_text("📖 بقرأ السيفي...")
    file = await doc.get_file()
    data = await file.download_as_bytearray()
    cv_text = extract_pdf(bytes(data))
    if not cv_text.strip():
        await msg.edit_text("⚠️ مقدرتش أقرأ الـ PDF. جرّب copy/paste النص.")
        return

    uid = update.effective_user.id
    with db() as con:
        con.execute(
            "INSERT INTO profiles(user_id, cv_text, updated_at) VALUES(?,?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET cv_text=excluded.cv_text, updated_at=excluded.updated_at",
            (uid, cv_text, datetime.now().isoformat())
        )
        con.commit()

    await msg.edit_text("🤖 بحلل السيفي بالـ AI...")
    row = None
    with db() as con:
        row = con.execute("SELECT name, field, exp FROM profiles WHERE user_id=?", (uid,)).fetchone()
    name  = row[0] if row and row[0] else "المرشح"
    field = row[1] if row and row[1] else "غير محدد"
    exp   = row[2] if row and row[2] else "غير محدد"

    prompt = f"""أنت خبير توظيف. حلّل السيفي التالي واكتب تقرير مختصر بالعربي:

المرشح: {name} | المجال: {field} | الخبرة: {exp}

السيفي:
{cv_text[:2500]}

اكتب:
## 💪 نقاط القوة (3 نقاط)
## 🎯 أنسب 5 مسميات وظيفية مع نسبة تطابق %
## 📈 مهارات يُنصح بتطويرها (3 مهارات)
## 💡 نصايح لسوق مصر وإنجلترا (3 نصايح)

اكتب بأسلوب مباشر ومشجع."""

    result = gemini(prompt)
    await msg.edit_text(f"✅ *تحليل السيفي*\n\n{result}", parse_mode="Markdown")

async def handle_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    text  = update.message.text.strip()
    uid   = update.effective_user.id
    state = ctx.user_data.get("awaiting")

    # ── Setup flow ──
    if state == "setup_name":
        ctx.user_data["setup_name"] = text
        ctx.user_data["awaiting"] = "setup_field"
        await update.message.reply_text(
            f"👋 أهلاً *{text}*!\n\nدلوقتي اكتب مجالك أو تخصصك:\n"
            "مثال: Software Engineer, Data Analyst, Compliance Officer...",
            parse_mode="Markdown",
        )
    elif state == "setup_field":
        ctx.user_data["setup_field"] = text
        ctx.user_data["awaiting"] = "setup_exp"
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("0-1 سنة", callback_data="exp|0-1")],
            [InlineKeyboardButton("2-4 سنين", callback_data="exp|2-4")],
            [InlineKeyboardButton("5-8 سنين", callback_data="exp|5-8")],
            [InlineKeyboardButton("9+ سنين",  callback_data="exp|9+")],
        ])
        await update.message.reply_text("📅 كام سنة خبرة عندك؟", reply_markup=kb)

    elif state == "cv_text_manual":
        with db() as con:
            con.execute(
                "INSERT INTO profiles(user_id, cv_text, updated_at) VALUES(?,?,?) "
                "ON CONFLICT(user_id) DO UPDATE SET cv_text=excluded.cv_text, updated_at=excluded.updated_at",
                (uid, text, datetime.now().isoformat())
            )
            con.commit()
        ctx.user_data["awaiting"] = None
        msg = await update.message.reply_text("🤖 بحلل السيفي...")
        prompt = f"حلّل السيفي التالي باختصار بالعربي:\n{text[:2500]}\n\nاكتب نقاط القوة والمسميات المناسبة."
        result = gemini(prompt)
        await msg.edit_text(f"✅ *تحليل السيفي*\n\n{result}", parse_mode="Markdown")

    else:
        # Default: treat as job search query
        await update.message.reply_text(
            "استخدم الأوامر أو القايمة 👇\n/help للمساعدة",
            reply_markup=main_menu(),
        )

# ── Callback query handler ────────────────────────────────────────────────────
async def handle_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data
    uid  = query.from_user.id

    # ── Main menu ──
    if data == "menu|search":
        await cmd_search_inline(query, ctx, uid)
    elif data == "menu|tracker":
        await cmd_tracker_inline(query, uid)
    elif data == "menu|visa":
        await cmd_visa_inline(query, ctx, uid)
    elif data == "menu|analyze":
        ctx.user_data["awaiting"] = "cv_text_manual"
        await query.edit_message_text("📄 ابعتلي نص السيفي أو ارفع PDF 📎")

    # ── Experience selection ──
    elif data.startswith("exp|"):
        exp = data.split("|")[1]
        name  = ctx.user_data.get("setup_name", "")
        field = ctx.user_data.get("setup_field", "")
        with db() as con:
            con.execute(
                "INSERT INTO profiles(user_id, name, field, exp, updated_at) VALUES(?,?,?,?,?) "
                "ON CONFLICT(user_id) DO UPDATE SET name=excluded.name, field=excluded.field, exp=excluded.exp, updated_at=excluded.updated_at",
                (uid, name, field, exp, datetime.now().isoformat())
            )
            con.commit()
        ctx.user_data["awaiting"] = None
        await query.edit_message_text(
            f"✅ *البروفايل اتحفظ!*\n\n"
            f"👤 الاسم: {name}\n"
            f"💼 المجال: {field}\n"
            f"📅 الخبرة: {exp} سنين\n\n"
            f"دلوقتي ابعتلي السيفي PDF أو استخدم /search 🚀",
            parse_mode="Markdown",
        )

    # ── Market selection ──
    elif data.startswith("search|"):
        market = data.split("|")[1]
        field  = ctx.user_data.get("search_field", "")
        cv     = ctx.user_data.get("cv_text", "")
        if not field:
            with db() as con:
                row = con.execute("SELECT field, cv_text FROM profiles WHERE user_id=?", (uid,)).fetchone()
            field = row[0] if row else "Software Engineer"
            cv    = row[1] if row else ""
        await do_search(query, uid, field, cv, market)

    # ── Job status update ──
    elif data.startswith("status|"):
        _, job_id, new_status = data.split("|")
        status_labels = {
            "applied": "✅ قدّمت", "interview": "🎤 انترفيو",
            "offer": "🏆 عرض وصل", "rejected": "❌ مرفوض",
        }
        with db() as con:
            con.execute("UPDATE jobs SET status=? WHERE id=? AND user_id=?",
                        (new_status, int(job_id), uid))
            con.commit()
        label = status_labels.get(new_status, new_status)
        await query.answer(f"تم التحديث: {label}", show_alert=False)
        # Refresh keyboard
        await query.edit_message_reply_markup(job_keyboard(int(job_id)))

    # ── Delete job ──
    elif data.startswith("delete|"):
        job_id = int(data.split("|")[1])
        with db() as con:
            con.execute("DELETE FROM jobs WHERE id=? AND user_id=?", (job_id, uid))
            con.commit()
        await query.edit_message_text("🗑 الوظيفة اتمسحت من التراكر.")

# ── Inline helpers ─────────────────────────────────────────────────────────────
async def cmd_search_inline(query, ctx, uid):
    with db() as con:
        row = con.execute("SELECT field, cv_text FROM profiles WHERE user_id=?", (uid,)).fetchone()
    if not row or not row[0]:
        await query.edit_message_text("⚠️ سجّل بياناتك أول بـ /setup")
        return
    field, cv = row
    ctx.user_data["search_field"] = field
    ctx.user_data["cv_text"] = cv or ""
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🇪🇬 مصر",   callback_data="search|egypt")],
        [InlineKeyboardButton("🇬🇧 إنجلترا", callback_data="search|uk")],
        [InlineKeyboardButton("🌍 الاتنين",  callback_data="search|both")],
    ])
    await query.edit_message_text(
        f"🔍 هدور على وظايف *{field}*\nاختار السوق:",
        parse_mode="Markdown", reply_markup=kb,
    )

async def cmd_tracker_inline(query, uid):
    with db() as con:
        rows = con.execute(
            "SELECT id, title, company, status, market FROM jobs WHERE user_id=? ORDER BY added_at DESC LIMIT 15",
            (uid,)
        ).fetchall()
    if not rows:
        await query.edit_message_text("📭 التراكر فاضي. ابحث وحفظ وظايف!")
        return
    status_map = {
        "saved":"📌","applied":"✅","interview":"🎤","offer":"🏆","rejected":"❌"
    }
    lines = [f"{status_map.get(r[3],'•')} *{r[1]}* @ {r[2]}" for r in rows]
    await query.edit_message_text("📊 *التراكر بتاعك:*\n\n" + "\n".join(lines),
                                   parse_mode="Markdown")

async def cmd_visa_inline(query, ctx, uid):
    with db() as con:
        row = con.execute("SELECT field FROM profiles WHERE user_id=?", (uid,)).fetchone()
    field = row[0] if row and row[0] else "Technology"
    await query.edit_message_text("🔍 بدور على شركات UK بتعمل فيزا...")
    prompt = f"اعمل قائمة بـ 12 شركة في إنجلترا بتعمل Skilled Worker Visa لمجال {field}. اكتب بالعربي."
    result = gemini(prompt)
    await query.edit_message_text(
        f"🏢 *شركات UK — Visa Sponsorship*\n\n{result}",
        parse_mode="Markdown",
    )

async def do_search(query, uid: int, field: str, cv: str, market: str):
    await query.edit_message_text(f"🔍 بدور على وظايف *{field}*...", parse_mode="Markdown")
    markets = ["egypt", "uk"] if market == "both" else [market]
    all_raw = []
    for m in markets:
        try:
            all_raw.extend(search_jobs_raw(field, m, n=5))
        except Exception as e:
            log.warning(f"Search error {m}: {e}")

    if not all_raw:
        await query.edit_message_text("😕 مفيش نتايج. جرّب تاني بعد شوية.")
        return

    await query.edit_message_text("🤖 الـ AI بيقيّم الوظايف...")
    jobs = enrich_jobs(all_raw, field, cv)

    # Save & send each job
    sent = 0
    for j in jobs[:8]:
        with db() as con:
            cur = con.execute(
                "INSERT INTO jobs(user_id, title, company, location, market, match_score, visa, url, why, status, added_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (uid, j.get("title",""), j.get("company",""), j.get("location",""),
                 j.get("market",""), j.get("match",70), 1 if j.get("visa") else 0,
                 j.get("url",""), j.get("why",""), "saved", datetime.now().isoformat())
            )
            job_db_id = cur.lastrowid
            con.commit()
        try:
            await query.message.reply_text(
                fmt_job(j),
                parse_mode="Markdown",
                reply_markup=job_keyboard(job_db_id),
                disable_web_page_preview=True,
            )
            sent += 1
        except Exception as e:
            log.warning(f"Send error: {e}")

    await query.message.reply_text(
        f"✅ لقيتلك *{sent}* وظيفة!\nاستخدم الأزرار تحت كل وظيفة لتتبع التقديم 👆",
        parse_mode="Markdown",
        reply_markup=main_menu(),
    )

# ── Main ───────────────────────────────────────────────────────────────────────
def main():
    if not TELEGRAM_TOKEN:
        raise RuntimeError("TELEGRAM_TOKEN مش موجود في المتغيرات!")

    init_db()
    log.info("✅ DB initialized")

    app = Application.builder().token(TELEGRAM_TOKEN).build()

    app.add_handler(CommandHandler("start",   cmd_start))
    app.add_handler(CommandHandler("help",    cmd_help))
    app.add_handler(CommandHandler("setup",   cmd_setup))
    app.add_handler(CommandHandler("search",  cmd_search))
    app.add_handler(CommandHandler("tracker", cmd_tracker))
    app.add_handler(CommandHandler("visa",    cmd_visa))
    app.add_handler(CommandHandler("analyze", cmd_analyze))
    app.add_handler(CommandHandler("export",  cmd_export))
    app.add_handler(MessageHandler(filters.Document.ALL, handle_document))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    app.add_handler(CallbackQueryHandler(handle_callback))

    log.info("🤖 Bot is running...")
    app.run_polling(drop_pending_updates=True)

if __name__ == "__main__":
    main()
