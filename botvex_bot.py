#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
BOTVEX Professional Telegram Shop
Python 3.10+ | python-telegram-bot 22.8
Run:
  pip install -r requirements.txt
  export BOT_TOKEN="..."
  export ADMIN_IDS="123456789,987654321"
  python botvex_bot.py

Payments are manual bank-transfer receipt review. No bank payment is verified automatically.
SQLite is suitable for testing/small deployments. On Render, its ordinary filesystem is
ephemeral; use a persistent disk or an external PostgreSQL database for durable production data.
"""
from __future__ import annotations

import os
import re
import csv
import io
import html
import json
import time
import shutil
import sqlite3
import logging
import asyncio
from pathlib import Path
from datetime import datetime, timezone
from contextlib import contextmanager
from typing import Optional

from telegram import (
    Update, InlineKeyboardButton, InlineKeyboardMarkup,
    ReplyKeyboardMarkup, KeyboardButton, InputFile,
)
from telegram.constants import ParseMode
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler, MessageHandler,
    ContextTypes, filters,
)

# ----------------------------- CONFIG -----------------------------------------
TOKEN = os.getenv("9112599745:AAHk_PIxmUJXrsJ8kGPVZl0bwCTKw_EeN-4", "9112599745:AAHk_PIxmUJXrsJ8kGPVZl0bwCTKw_EeN-4").strip()
ADMIN_IDS = {int(x) for x in os.getenv("8546296045", "8546296045").split(",") if x.strip().isdigit()}
DB_PATH = os.getenv("DB_PATH", "botvex.sqlite3")
SHOP_NAME = os.getenv("SHOP_NAME", "BOTVEX")
CURRENCY = os.getenv("CURRENCY", "تومان")
PAGE_SIZE = 8
MAX_TEXT = 3900
SUPPORT_DEFAULT = "برای پشتیبانی از طریق راه ارتباطی اعلام‌شده در کانال اقدام کنید."
CHANNEL_DEFAULT = "https://t.me/BOTVEXSHOP"

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
log = logging.getLogger("botvex")


# ----------------------------- DATABASE ---------------------------------------
@contextmanager
def db():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def init_db():
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS users(
          user_id INTEGER PRIMARY KEY, username TEXT NOT NULL DEFAULT '',
          full_name TEXT NOT NULL DEFAULT '', joined_at TEXT NOT NULL,
          last_seen TEXT NOT NULL, blocked INTEGER NOT NULL DEFAULT 0,
          referred_by INTEGER
        );
        CREATE TABLE IF NOT EXISTS products(
          id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,
          description TEXT NOT NULL DEFAULT '', price INTEGER NOT NULL CHECK(price>=0),
          stock INTEGER NOT NULL DEFAULT -1, category TEXT NOT NULL DEFAULT 'عمومی',
          active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS cart(
          user_id INTEGER NOT NULL, product_id INTEGER NOT NULL, quantity INTEGER NOT NULL,
          PRIMARY KEY(user_id, product_id),
          FOREIGN KEY(user_id) REFERENCES users(user_id) ON DELETE CASCADE,
          FOREIGN KEY(product_id) REFERENCES products(id)
        );
        CREATE TABLE IF NOT EXISTS orders(
          id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
          total INTEGER NOT NULL, discount INTEGER NOT NULL DEFAULT 0,
          coupon_code TEXT NOT NULL DEFAULT '', status TEXT NOT NULL,
          receipt_file_id TEXT, receipt_type TEXT, created_at TEXT NOT NULL,
          updated_at TEXT NOT NULL, admin_note TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS order_items(
          id INTEGER PRIMARY KEY AUTOINCREMENT, order_id INTEGER NOT NULL,
          product_id INTEGER, title TEXT NOT NULL, quantity INTEGER NOT NULL,
          unit_price INTEGER NOT NULL,
          FOREIGN KEY(order_id) REFERENCES orders(id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS coupons(
          code TEXT PRIMARY KEY, percent INTEGER NOT NULL,
          max_uses INTEGER NOT NULL DEFAULT 0, used INTEGER NOT NULL DEFAULT 0,
          expires_at TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS coupon_uses(
          code TEXT NOT NULL, user_id INTEGER NOT NULL, order_id INTEGER NOT NULL,
          PRIMARY KEY(code,user_id,order_id)
        );
        CREATE TABLE IF NOT EXISTS wallet(
          user_id INTEGER PRIMARY KEY, balance INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS wallet_transactions(
          id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
          amount INTEGER NOT NULL, kind TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
          created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS referrals(
          inviter_id INTEGER NOT NULL, invited_id INTEGER NOT NULL UNIQUE,
          created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS logs(
          id INTEGER PRIMARY KEY AUTOINCREMENT, actor_id INTEGER,
          action TEXT NOT NULL, details TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL
        );
        """)
        defaults = {
            "shop_name": SHOP_NAME,
            "welcome": f"به فروشگاه {SHOP_NAME} خوش آمدید.",
            "card_info": "اطلاعات کارت هنوز توسط مدیریت تنظیم نشده است.",
            "support_text": SUPPORT_DEFAULT,
            "channel_url": CHANNEL_DEFAULT,
            "rules": "پس از ثبت سفارش، مبلغ را پرداخت و تصویر رسید را ارسال کنید. سفارش پس از بررسی مدیریت پردازش می‌شود.",
            "referral_reward": "0",
        }
        for k, v in defaults.items():
            c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)", (k, v))
        if c.execute("SELECT COUNT(*) n FROM products").fetchone()["n"] == 0:
            samples = [
                ("طراحی ربات تلگرام", "ساخت ربات اختصاصی با امکانات توافق‌شده", 600000, -1, "خدمات طراحی"),
                ("ادیت عکس", "ویرایش و اصلاح عکس", 50000, -1, "طراحی"),
                ("فتوشاپ", "خدمات فتوشاپ", 50000, -1, "طراحی"),
                ("بنر متنی", "طراحی بنر متنی", 40000, -1, "طراحی"),
                ("بنر تصویری", "طراحی بنر تصویری", 40000, -1, "طراحی"),
                ("طراحی لوگو", "طراحی لوگوی اختصاصی", 40000, -1, "طراحی"),
                ("۱۰ عضو معرفی", "افزایش عضو طبق شرایط توافق‌شده", 20000, -1, "تبلیغات"),
            ]
            c.executemany(
                "INSERT INTO products(title,description,price,stock,category,created_at) VALUES(?,?,?,?,?,?)",
                [(*p, utcnow()) for p in samples],
            )


def setting(key: str, default: str = "") -> str:
    with db() as c:
        r = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return r["value"] if r else default


def set_setting(key: str, value: str):
    with db() as c:
        c.execute(
            "INSERT INTO settings(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value)
        )


def log_action(actor: Optional[int], action: str, details: str = ""):
    with db() as c:
        c.execute("INSERT INTO logs(actor_id,action,details,created_at) VALUES(?,?,?,?)",
                  (actor, action, details[:1000], utcnow()))


def admin(uid: int) -> bool:
    return uid in ADMIN_IDS


def money(n: int) -> str:
    return f"{int(n):,} {CURRENCY}"


def esc(value) -> str:
    return html.escape(str(value), quote=True)


def menu(is_admin: bool = False):
    rows = [
        [KeyboardButton("🛍 فروشگاه"), KeyboardButton("🧺 سبد خرید")],
        [KeyboardButton("📦 سفارش‌های من"), KeyboardButton("👛 کیف پول")],
        [KeyboardButton("🎁 کد تخفیف"), KeyboardButton("👥 دعوت دوستان")],
        [KeyboardButton("📞 پشتیبانی"), KeyboardButton("📢 کانال")],
        [KeyboardButton("ℹ️ راهنما")],
    ]
    if is_admin:
        rows.append([KeyboardButton("⚙️ مدیریت")])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)


async def say(update: Update, text: str, **kwargs):
    target = update.effective_message
    if target:
        await target.reply_text(text[:MAX_TEXT], **kwargs)


async def safe_send(context, uid: int, text: str, **kwargs):
    try:
        return await context.bot.send_message(uid, text[:MAX_TEXT], **kwargs)
    except Exception as e:
        log.info("Could not message %s: %s", uid, e)
        return None


def admin_kb():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📊 آمار", callback_data="a:stats"),
         InlineKeyboardButton("📦 سفارش‌ها", callback_data="a:orders")],
        [InlineKeyboardButton("➕ محصول جدید", callback_data="a:add"),
         InlineKeyboardButton("🧰 محصولات", callback_data="a:products")],
        [InlineKeyboardButton("💳 اطلاعات پرداخت", callback_data="a:card"),
         InlineKeyboardButton("📞 پشتیبانی", callback_data="a:support")],
        [InlineKeyboardButton("👋 پیام خوش‌آمد", callback_data="a:welcome"),
         InlineKeyboardButton("📢 لینک کانال", callback_data="a:channel")],
        [InlineKeyboardButton("📜 قوانین", callback_data="a:rules"),
         InlineKeyboardButton("📣 پیام همگانی", callback_data="a:broadcast")],
        [InlineKeyboardButton("🎟 ساخت کد تخفیف", callback_data="a:coupon"),
         InlineKeyboardButton("💰 پاداش دعوت", callback_data="a:reward")],
        [InlineKeyboardButton("💾 پشتیبان دیتابیس", callback_data="a:backup")],
    ])


# ----------------------------- USER FLOWS -------------------------------------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    if not u:
        return
    ref = None
    if context.args and context.args[0].startswith("ref_"):
        try:
            candidate = int(context.args[0][4:])
            if candidate != u.id:
                ref = candidate
        except ValueError:
            pass
    with db() as c:
        old = c.execute("SELECT user_id FROM users WHERE user_id=?", (u.id,)).fetchone()
        c.execute(
            "INSERT INTO users(user_id,username,full_name,joined_at,last_seen,referred_by) "
            "VALUES(?,?,?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET "
            "username=excluded.username,full_name=excluded.full_name,last_seen=excluded.last_seen",
            (u.id, u.username or "", u.full_name or "", utcnow(), utcnow(), ref)
        )
        c.execute("INSERT OR IGNORE INTO wallet(user_id,balance) VALUES(?,0)", (u.id,))
        if not old and ref:
            inviter = c.execute("SELECT user_id FROM users WHERE user_id=?", (ref,)).fetchone()
            if inviter:
                c.execute("INSERT OR IGNORE INTO referrals(inviter_id,invited_id,created_at) VALUES(?,?,?)",
                          (ref, u.id, utcnow()))
                reward = int(setting("referral_reward", "0") or 0)
                if reward > 0:
                    c.execute("UPDATE wallet SET balance=balance+? WHERE user_id=?", (reward, ref))
                    c.execute("INSERT INTO wallet_transactions(user_id,amount,kind,note,created_at) VALUES(?,?,?,?,?)",
                              (ref, reward, "referral", f"دعوت کاربر {u.id}", utcnow()))
    log_action(u.id, "start")
    await say(update, esc(setting("welcome", f"به {SHOP_NAME} خوش آمدید.")),
              reply_markup=menu(admin(u.id)), parse_mode=ParseMode.HTML)


async def products(update: Update, context: ContextTypes.DEFAULT_TYPE, page=0, category=None):
    with db() as c:
        cats = [r["category"] for r in c.execute(
            "SELECT DISTINCT category FROM products WHERE active=1 ORDER BY category").fetchall()]
        where = "active=1"
        args = []
        if category:
            where += " AND category=?"
            args.append(category)
        total = c.execute(f"SELECT COUNT(*) n FROM products WHERE {where}", args).fetchone()["n"]
        rows = c.execute(f"SELECT * FROM products WHERE {where} ORDER BY title LIMIT ? OFFSET ?",
                         (*args, PAGE_SIZE, page * PAGE_SIZE)).fetchall()
    if not rows:
        await say(update, "در این دسته محصول فعالی وجود ندارد.")
        return
    kb = []
    if not category and len(cats) > 1:
        for i in range(0, len(cats), 2):
            pair = cats[i:i+2]
            kb.append([InlineKeyboardButton(f"📂 {x}", callback_data="cat:"+x) for x in pair])
    for p in rows:
        stock = "نامحدود" if p["stock"] < 0 else str(p["stock"])
        kb.append([InlineKeyboardButton(
            f'{p["title"]} | {money(p["price"])} | موجودی {stock}',
            callback_data=f'p:{p["id"]}'
        )])
    nav = []
    if page:
        nav.append(InlineKeyboardButton("⬅️ قبلی", callback_data=f"pg:{page-1}"))
    if (page+1)*PAGE_SIZE < total:
        nav.append(InlineKeyboardButton("بعدی ➡️", callback_data=f"pg:{page+1}"))
    if nav:
        kb.append(nav)
    await say(update, "🛍 <b>فروشگاه BOTVEX</b>\nبرای مشاهده جزئیات انتخاب کن:",
              reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)


async def product_card(q, pid: int):
    with db() as c:
        p = c.execute("SELECT * FROM products WHERE id=? AND active=1", (pid,)).fetchone()
    if not p:
        await q.answer("این محصول در دسترس نیست.", show_alert=True)
        return
    stock = "نامحدود" if p["stock"] < 0 else str(p["stock"])
    text = (f"🛍 <b>{esc(p['title'])}</b>\n📂 {esc(p['category'])}\n"
            f"💰 {money(p['price'])}\n📦 موجودی: {stock}\n\n{esc(p['description'])}")
    await q.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup([
        [InlineKeyboardButton("➕ افزودن به سبد", callback_data=f"add:{pid}")],
        [InlineKeyboardButton("🔙 فروشگاه", callback_data="shop")],
    ]))


async def add_to_cart(q, uid: int, pid: int):
    with db() as c:
        p = c.execute("SELECT * FROM products WHERE id=? AND active=1", (pid,)).fetchone()
        if not p:
            await q.answer("محصول موجود نیست.", show_alert=True); return
        r = c.execute("SELECT quantity FROM cart WHERE user_id=? AND product_id=?", (uid,pid)).fetchone()
        qty = (r["quantity"] if r else 0) + 1
        if p["stock"] >= 0 and qty > p["stock"]:
            await q.answer("موجودی کافی نیست.", show_alert=True); return
        c.execute("INSERT INTO cart(user_id,product_id,quantity) VALUES(?,?,1) "
                  "ON CONFLICT(user_id,product_id) DO UPDATE SET quantity=quantity+1", (uid,pid))
    await q.answer("به سبد خرید اضافه شد ✅")


async def show_cart(target, uid: int):
    with db() as c:
        rows = c.execute(
            "SELECT p.id,p.title,p.price,p.stock,cart.quantity FROM cart "
            "JOIN products p ON p.id=cart.product_id WHERE cart.user_id=? AND p.active=1",
            (uid,)).fetchall()
    if not rows:
        await target.reply_text("🧺 سبد خریدت خالیه.")
        return
    total = sum(r["price"]*r["quantity"] for r in rows)
    lines = ["🧺 <b>سبد خرید</b>"]
    kb = []
    for r in rows:
        lines.append(f"• {esc(r['title'])} × {r['quantity']} — {money(r['price']*r['quantity'])}")
        kb.append([InlineKeyboardButton("➖", callback_data=f"dec:{r['id']}"),
                   InlineKeyboardButton("➕", callback_data=f"inc:{r['id']}"),
                   InlineKeyboardButton("🗑", callback_data=f"del:{r['id']}")])
    lines.append(f"\n💳 <b>جمع کل: {money(total)}</b>")
    kb.extend([[InlineKeyboardButton("🎟 اعمال کد تخفیف", callback_data="coupon")],
               [InlineKeyboardButton("✅ ثبت سفارش", callback_data="checkout")],
               [InlineKeyboardButton("🧹 خالی‌کردن سبد", callback_data="clear")]])
    await target.reply_text("\n".join(lines), parse_mode=ParseMode.HTML,
                            reply_markup=InlineKeyboardMarkup(kb))


async def cart_change(q, uid, pid, action):
    with db() as c:
        r = c.execute("SELECT cart.quantity,p.stock FROM cart JOIN products p ON p.id=cart.product_id "
                      "WHERE cart.user_id=? AND product_id=?", (uid,pid)).fetchone()
        if not r:
            await q.answer("مورد پیدا نشد."); return
        qty = r["quantity"] + (1 if action == "inc" else -1)
        if action == "inc" and r["stock"] >= 0 and qty > r["stock"]:
            await q.answer("موجودی کافی نیست.", show_alert=True); return
        if action == "del" or qty <= 0:
            c.execute("DELETE FROM cart WHERE user_id=? AND product_id=?", (uid,pid))
        else:
            c.execute("UPDATE cart SET quantity=? WHERE user_id=? AND product_id=?", (qty,uid,pid))
    await q.answer("سبد به‌روزرسانی شد.")
    await q.message.reply_text("🧺 سبد خرید به‌روزرسانی شد؛")
    await show_cart(q.message, uid)


def valid_coupon(code: str, uid: int):
    with db() as c:
        row = c.execute("SELECT * FROM coupons WHERE code=? AND active=1", (code.upper(),)).fetchone()
        if not row:
            return None
        if row["max_uses"] and row["used"] >= row["max_uses"]:
            return None
        if row["expires_at"] and row["expires_at"] < utcnow():
            return None
        return row


async def checkout(q, uid: int, context):
    with db() as c:
        rows = c.execute("SELECT p.*,cart.quantity FROM cart JOIN products p ON p.id=cart.product_id "
                         "WHERE cart.user_id=? AND p.active=1", (uid,)).fetchall()
        if not rows:
            await q.answer("سبد خرید خالی است.", show_alert=True); return
        for p in rows:
            if p["stock"] >= 0 and p["quantity"] > p["stock"]:
                await q.answer(f"موجودی {p['title']} کافی نیست.", show_alert=True); return
        subtotal = sum(p["price"]*p["quantity"] for p in rows)
        code = context.user_data.get("coupon_code", "")
        discount = 0
        coupon = valid_coupon(code, uid) if code else None
        if coupon:
            discount = subtotal * coupon["percent"] // 100
        total = max(0, subtotal-discount)
        cur = c.execute("INSERT INTO orders(user_id,total,discount,coupon_code,status,created_at,updated_at) "
                        "VALUES(?,?,?,?,?,?,?)",
                        (uid,total,discount,code if coupon else "", "awaiting_receipt",utcnow(),utcnow()))
        oid = cur.lastrowid
        for p in rows:
            c.execute("INSERT INTO order_items(order_id,product_id,title,quantity,unit_price) VALUES(?,?,?,?,?)",
                      (oid,p["id"],p["title"],p["quantity"],p["price"]))
        c.execute("DELETE FROM cart WHERE user_id=?", (uid,))
        if coupon:
            c.execute("UPDATE coupons SET used=used+1 WHERE code=?", (code,))
            c.execute("INSERT INTO coupon_uses(code,user_id,order_id) VALUES(?,?,?)", (code,uid,oid))
    context.user_data.pop("coupon_code", None)
    lines = [f"✅ <b>سفارش #{oid} ثبت شد.</b>"]
    for p in rows:
        lines.append(f"• {esc(p['title'])} × {p['quantity']} — {money(p['price']*p['quantity'])}")
    if discount:
        lines.append(f"تخفیف: {money(discount)}")
    lines += [f"\n💳 <b>مبلغ قابل پرداخت: {money(total)}</b>",
              f"\n{esc(setting('card_info'))}", "", esc(setting("rules")),"",
              "بعد از پرداخت، عکس یا فایل رسید را همین‌جا بفرست."]
    await q.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)
    for aid in ADMIN_IDS:
        await safe_send(context, aid, f"🆕 سفارش جدید #{oid}\nکاربر: {uid}\nمبلغ: {money(total)}")
    await q.answer("سفارش ثبت شد.")


async def receive_receipt(update: Update, context: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    if not u or admin(u.id):
        return
    msg = update.effective_message
    if not msg:
        return
    fid = typ = None
    if msg.photo:
        fid, typ = msg.photo[-1].file_id, "photo"
    elif msg.document:
        fid, typ = msg.document.file_id, "document"
    if not fid:
        return
    with db() as c:
        order = c.execute("SELECT * FROM orders WHERE user_id=? AND status='awaiting_receipt' "
                          "ORDER BY id DESC LIMIT 1", (u.id,)).fetchone()
        if not order:
            await msg.reply_text("سفارش در انتظار رسید پیدا نشد. ابتدا سفارش ثبت کن.")
            return
        c.execute("UPDATE orders SET receipt_file_id=?,receipt_type=?,status='pending_review',updated_at=? "
                  "WHERE id=?", (fid,typ,utcnow(),order["id"]))
        items = c.execute("SELECT title,quantity,unit_price FROM order_items WHERE order_id=?",
                          (order["id"],)).fetchall()
    await msg.reply_text(f"🧾 رسید سفارش #{order['id']} دریافت شد و برای مدیریت ارسال شد.")
    caption = (f"🧾 <b>رسید سفارش #{order['id']}</b>\nکاربر: <code>{u.id}</code>\n"
               f"مبلغ: {money(order['total'])}\n" +
               "\n".join(f"• {esc(x['title'])} × {x['quantity']}" for x in items))
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ تأیید پرداخت", callback_data=f"ok:{order['id']}"),
        InlineKeyboardButton("❌ رد رسید", callback_data=f"no:{order['id']}")
    ]])
    for aid in ADMIN_IDS:
        try:
            if typ == "photo":
                await context.bot.send_photo(aid,fid,caption=caption,parse_mode=ParseMode.HTML,reply_markup=kb)
            else:
                await context.bot.send_document(aid,fid,caption=caption,parse_mode=ParseMode.HTML,reply_markup=kb)
        except Exception as e:
            log.warning("Receipt forwarding to admin %s failed: %s", aid,e)


async def orders_user(update: Update, uid: int):
    with db() as c:
        rows = c.execute("SELECT * FROM orders WHERE user_id=? ORDER BY id DESC LIMIT 15",(uid,)).fetchall()
    if not rows:
        await say(update,"هنوز سفارشی ثبت نکردی."); return
    labels={"awaiting_receipt":"در انتظار رسید","pending_review":"در انتظار بررسی",
            "approved":"تأیید شده","rejected":"رد شده"}
    for o in rows:
        await say(update,f"سفارش #{o['id']} | {money(o['total'])}\nوضعیت: {labels.get(o['status'],o['status'])}")


async def wallet_user(update: Update, uid: int):
    with db() as c:
        c.execute("INSERT OR IGNORE INTO wallet(user_id,balance) VALUES(?,0)",(uid,))
        bal=c.execute("SELECT balance FROM wallet WHERE user_id=?",(uid,)).fetchone()["balance"]
        tx=c.execute("SELECT amount,kind,note FROM wallet_transactions WHERE user_id=? ORDER BY id DESC LIMIT 5",(uid,)).fetchall()
    text=f"👛 <b>کیف پول</b>\nموجودی: <b>{money(bal)}</b>"
    if tx:
        text+="\n\nتراکنش‌های اخیر:\n"+"\n".join(f"• {money(x['amount'])} | {esc(x['note'])}" for x in tx)
    await say(update,text,parse_mode=ParseMode.HTML)


async def referral_user(update: Update, context: ContextTypes.DEFAULT_TYPE, uid: int):
    me=await context.bot.get_me()
    with db() as c:
        n=c.execute("SELECT COUNT(*) n FROM referrals WHERE inviter_id=?",(uid,)).fetchone()["n"]
    reward=int(setting("referral_reward","0") or 0)
    await say(update,f"👥 لینک دعوت شما:\nhttps://t.me/{me.username}?start=ref_{uid}\n\n"
                     f"دعوت‌های ثبت‌شده: {n}\nپاداش هر دعوت: {money(reward)}")


async def apply_coupon_prompt(update: Update, context):
    context.user_data["await_coupon"]=True
    await say(update,"کد تخفیف را ارسال کن. برای لغو /cancel را بزن.")


async def text_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg=update.effective_message
    u=update.effective_user
    if not msg or not msg.text or not u:
        return
    text=msg.text.strip()
    if text.startswith("/"):
        return
    if context.user_data.get("admin_state"):
        await admin_input(update,context); return
    if context.user_data.pop("await_coupon",False):
        coupon=valid_coupon(text,u.id)
        if not coupon:
            await msg.reply_text("کد تخفیف معتبر نیست یا منقضی شده.")
        else:
            context.user_data["coupon_code"]=coupon["code"]
            await msg.reply_text(f"✅ کد تخفیف {coupon['percent']}٪ ذخیره شد. حالا از سبد خرید ثبت سفارش کن.")
        return
    routes={
        "🛍 فروشگاه":lambda:products(update,context),
        "🧺 سبد خرید":lambda:show_cart(msg,u.id),
        "📦 سفارش‌های من":lambda:orders_user(update,u.id),
        "👛 کیف پول":lambda:wallet_user(update,u.id),
        "🎁 کد تخفیف":lambda:apply_coupon_prompt(update,context),
        "👥 دعوت دوستان":lambda:referral_user(update,context,u.id),
        "📞 پشتیبانی":lambda:say(update,esc(setting("support_text",SUPPORT_DEFAULT)),parse_mode=ParseMode.HTML),
        "📢 کانال":lambda:say(update,setting("channel_url",CHANNEL_DEFAULT)),
        "ℹ️ راهنما":lambda:say(update,"از فروشگاه محصول انتخاب کن، به سبد اضافه کن و سفارش را ثبت کن. سپس پرداخت و رسید را ارسال کن."),
        "⚙️ مدیریت":lambda:admin_panel(update,context),
    }
    fn=routes.get(text)
    if fn:
        await fn()
    else:
        await msg.reply_text("از دکمه‌های منو استفاده کن یا /start را بزن.")


# ----------------------------- ADMIN ------------------------------------------
async def admin_panel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not admin(update.effective_user.id):
        await say(update,"⛔ دسترسی ندارید."); return
    context.user_data.pop("admin_state",None)
    await say(update,"⚙️ <b>پنل مدیریت BOTVEX</b>",reply_markup=admin_kb(),parse_mode=ParseMode.HTML)


async def admin_stats(q):
    with db() as c:
        users=c.execute("SELECT COUNT(*) n FROM users").fetchone()["n"]
        products_n=c.execute("SELECT COUNT(*) n FROM products WHERE active=1").fetchone()["n"]
        orders=c.execute("SELECT COUNT(*) n FROM orders").fetchone()["n"]
        pending=c.execute("SELECT COUNT(*) n FROM orders WHERE status='pending_review'").fetchone()["n"]
        sales=c.execute("SELECT COALESCE(SUM(total),0) n FROM orders WHERE status='approved'").fetchone()["n"]
    await q.edit_message_text(f"📊 آمار BOTVEX\nکاربران: {users}\nمحصولات فعال: {products_n}\n"
                              f"کل سفارش‌ها: {orders}\nرسیدهای در انتظار: {pending}\n"
                              f"فروش تأییدشده: {money(sales)}",reply_markup=admin_kb())


async def admin_orders(q):
    with db() as c:
        rows=c.execute("SELECT * FROM orders WHERE status IN ('pending_review','awaiting_receipt') "
                       "ORDER BY id DESC LIMIT 20").fetchall()
    if not rows:
        await q.edit_message_text("سفارش بازی وجود ندارد.",reply_markup=admin_kb());return
    await q.edit_message_text("📦 سفارش‌های اخیر (برای رسیدهای ارسال‌شده از دکمه‌های پیام رسید استفاده کن):")
    for o in rows:
        await q.message.reply_text(f"#{o['id']} | کاربر {o['user_id']} | {money(o['total'])} | {o['status']}")


async def admin_products(q):
    with db() as c:
        rows=c.execute("SELECT * FROM products ORDER BY id DESC LIMIT 30").fetchall()
    if not rows:
        await q.edit_message_text("محصولی ثبت نشده.",reply_markup=admin_kb());return
    await q.edit_message_text("🧰 مدیریت محصولات:")
    for p in rows:
        status="فعال" if p["active"] else "غیرفعال"
        kb=InlineKeyboardMarkup([
            [InlineKeyboardButton("فعال/غیرفعال",callback_data=f"toggle:{p['id']}"),
             InlineKeyboardButton("موجودی",callback_data=f"stock:{p['id']}")],
            [InlineKeyboardButton("حذف",callback_data=f"remove:{p['id']}")]
        ])
        await q.message.reply_text(f"#{p['id']} {esc(p['title'])}\n{money(p['price'])} | موجودی {p['stock']} | {status}",
                                   parse_mode=ParseMode.HTML,reply_markup=kb)


async def begin_input(q,context,state,prompt):
    context.user_data["admin_state"]=state
    await q.message.reply_text(prompt+"\n\nبرای لغو /cancel را بفرست.")


async def admin_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    u=update.effective_user
    if not admin(u.id):
        context.user_data.pop("admin_state",None);return
    state=context.user_data.get("admin_state")
    value=update.effective_message.text.strip()
    if value=="/cancel":
        context.user_data.pop("admin_state",None)
        await update.effective_message.reply_text("لغو شد.");return
    if state=="add":
        parts=[x.strip() for x in value.split("|",4)]
        if len(parts)!=5 or not parts[0] or not parts[1].isdigit() or not re.fullmatch(r"-1|0|[1-9]\d*",parts[2]):
            await update.effective_message.reply_text("قالب:\nنام | قیمت | موجودی (-1 نامحدود) | دسته | توضیحات");return
        with db() as c:
            c.execute("INSERT INTO products(title,price,stock,category,description,created_at) VALUES(?,?,?,?,?,?)",
                      (parts[0][:100],int(parts[1]),int(parts[2]),parts[3][:60],parts[4][:800],utcnow()))
        context.user_data.pop("admin_state",None)
        await update.effective_message.reply_text("✅ محصول اضافه شد.",reply_markup=menu(True));return
    if state in ("card","support","welcome","channel","rules"):
        keys={"card":"card_info","support":"support_text","welcome":"welcome","channel":"channel_url","rules":"rules"}
        if state=="channel" and not value.startswith(("https://","http://")):
            await update.effective_message.reply_text("لینک معتبر ارسال کن.");return
        set_setting(keys[state],value[:2000])
        context.user_data.pop("admin_state",None)
        await update.effective_message.reply_text("✅ ذخیره شد.",reply_markup=menu(True));return
    if state=="broadcast":
        context.user_data.pop("admin_state",None)
        with db() as c:
            ids=[r["user_id"] for r in c.execute("SELECT user_id FROM users WHERE blocked=0").fetchall()]
        sent=0
        for uid in ids:
            if await safe_send(context,uid,value): sent+=1
            await asyncio.sleep(.04)
        await update.effective_message.reply_text(f"ارسال تمام شد: {sent}/{len(ids)}")
        return
    if state=="coupon":
        parts=[x.strip() for x in value.split("|")]
        if len(parts)<2 or not parts[1].isdigit() or not 1<=int(parts[1])<=90:
            await update.effective_message.reply_text("قالب: CODE | درصد 1 تا 90 | حداکثر استفاده (اختیاری)");return
        limit=int(parts[2]) if len(parts)>2 and parts[2].isdigit() else 0
        with db() as c:
            c.execute("INSERT OR REPLACE INTO coupons(code,percent,max_uses,used,active) VALUES(?,?,?,0,1)",
                      (parts[0].upper(),int(parts[1]),limit))
        context.user_data.pop("admin_state",None)
        await update.effective_message.reply_text("✅ کد تخفیف ساخته شد.");return
    if state=="reward":
        if not value.isdigit():
            await update.effective_message.reply_text("مبلغ پاداش را به عدد وارد کن.");return
        set_setting("referral_reward",value)
        context.user_data.pop("admin_state",None)
        await update.effective_message.reply_text("✅ پاداش دعوت ذخیره شد.");return
    if state=="stock":
        if not re.fullmatch(r"-1|0|[1-9]\d*",value):
            await update.effective_message.reply_text("عدد معتبر بفرست؛ 1- یعنی نامحدود.");return
        pid=context.user_data.pop("stock_pid",None)
        with db() as c:c.execute("UPDATE products SET stock=? WHERE id=?",(int(value),pid))
        context.user_data.pop("admin_state",None)
        await update.effective_message.reply_text("✅ موجودی تغییر کرد.");return


async def set_order_result(q,context,oid,approved):
    with db() as c:
        o=c.execute("SELECT * FROM orders WHERE id=?",(oid,)).fetchone()
        if not o:
            await q.answer("سفارش پیدا نشد.",show_alert=True);return
        if o["status"]!="pending_review":
            await q.answer("این سفارش قبلاً بررسی شده یا رسیدی ندارد.",show_alert=True);return
        items=c.execute("SELECT * FROM order_items WHERE order_id=?",(oid,)).fetchall()
        if approved:
            for item in items:
                if item["product_id"]:
                    p=c.execute("SELECT stock FROM products WHERE id=?",(item["product_id"],)).fetchone()
                    if p and p["stock"]>=0 and p["stock"]<item["quantity"]:
                        await q.answer("موجودی کافی نیست؛ ابتدا اصلاح کن.",show_alert=True);return
            for item in items:
                if item["product_id"]:
                    c.execute("UPDATE products SET stock=stock-? WHERE id=? AND stock>=0",
                              (item["quantity"],item["product_id"]))
        status="approved" if approved else "rejected"
        c.execute("UPDATE orders SET status=?,updated_at=? WHERE id=?",(status,utcnow(),oid))
    result="تأیید شد ✅" if approved else "رد شد ❌"
    msg=(f"پرداخت سفارش #{oid} {result}\n"+
         ("سفارش شما تأیید شد. برای هماهنگی ادامه کار با پشتیبانی در تماس باشید."
          if approved else "رسید پرداخت تأیید نشد؛ برای پیگیری با پشتیبانی تماس بگیرید."))
    await safe_send(context,o["user_id"],msg)
    await q.answer(result)
    try: await q.edit_message_reply_markup(reply_markup=None)
    except Exception: pass
    log_action(q.from_user.id,"order_review",f"{oid}:{status}")


async def callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q=update.callback_query
    data=q.data or ""
    uid=q.from_user.id
    if data.startswith("a:") and not admin(uid):
        await q.answer("دسترسی ندارید.",show_alert=True);return
    await q.answer()
    if data=="shop":
        await q.edit_message_text("برای باز کردن فروشگاه /start را بزن یا از منوی اصلی استفاده کن.")
    elif data.startswith("p:"):
        await product_card(q,int(data.split(":")[1]))
    elif data.startswith("add:"):
        await add_to_cart(q,uid,int(data.split(":")[1]))
    elif data.startswith("pg:"):
        # Pagination from an inline message; render directly.
        page=int(data.split(":")[1])
        with db() as c:
            rows=c.execute("SELECT * FROM products WHERE active=1 ORDER BY title LIMIT ? OFFSET ?",
                           (PAGE_SIZE,page*PAGE_SIZE)).fetchall()
            total=c.execute("SELECT COUNT(*) n FROM products WHERE active=1").fetchone()["n"]
        kb=[[InlineKeyboardButton(f"{p['title']} | {money(p['price'])}",callback_data=f"p:{p['id']}")] for p in rows]
        nav=[]
        if page:nav.append(InlineKeyboardButton("⬅️ قبلی",callback_data=f"pg:{page-1}"))
        if (page+1)*PAGE_SIZE<total:nav.append(InlineKeyboardButton("بعدی ➡️",callback_data=f"pg:{page+1}"))
        if nav:kb.append(nav)
        await q.edit_message_text("🛍 محصولات:",reply_markup=InlineKeyboardMarkup(kb))
    elif data.startswith("cat:"):
        cat=data[4:]
        with db() as c:
            rows=c.execute("SELECT * FROM products WHERE active=1 AND category=? ORDER BY title",(cat,)).fetchall()
        kb=[[InlineKeyboardButton(f"{p['title']} | {money(p['price'])}",callback_data=f"p:{p['id']}")] for p in rows]
        kb.append([InlineKeyboardButton("همه محصولات",callback_data="pg:0")])
        await q.edit_message_text(f"📂 {esc(cat)}",reply_markup=InlineKeyboardMarkup(kb),parse_mode=ParseMode.HTML)
    elif data.startswith(("inc:","dec:","del:")):
        action,pid=data.split(":");await cart_change(q,uid,int(pid),action)
    elif data=="clear":
        with db() as c:c.execute("DELETE FROM cart WHERE user_id=?",(uid,))
        await q.edit_message_text("سبد خرید خالی شد.")
    elif data=="checkout":
        await checkout(q,uid,context)
    elif data=="coupon":
        context.user_data["await_coupon"]=True
        await q.message.reply_text("کد تخفیف را ارسال کن؛ برای لغو /cancel.")
    elif data.startswith("ok:") or data.startswith("no:"):
        if not admin(uid):return
        await set_order_result(q,context,int(data.split(":")[1]),data.startswith("ok:"))
    elif data.startswith("toggle:") and admin(uid):
        pid=int(data.split(":")[1])
        with db() as c:c.execute("UPDATE products SET active=1-active WHERE id=?",(pid,))
        await q.answer("وضعیت تغییر کرد.")
    elif data.startswith("remove:") and admin(uid):
        pid=int(data.split(":")[1])
        with db() as c:c.execute("UPDATE products SET active=0 WHERE id=?",(pid,))
        await q.answer("محصول غیرفعال شد.")
    elif data.startswith("stock:") and admin(uid):
        context.user_data["stock_pid"]=int(data.split(":")[1])
        await begin_input(q,context,"stock","موجودی جدید را بفرست؛ 1- یعنی نامحدود.")
    elif data.startswith("a:"):
        action=data[2:]
        if action=="stats":await admin_stats(q)
        elif action=="orders":await admin_orders(q)
        elif action=="products":await admin_products(q)
        elif action=="add":await begin_input(q,context,"add","نام | قیمت | موجودی (-1 نامحدود) | دسته | توضیحات")
        elif action in ("card","support","welcome","channel","rules","broadcast","coupon","reward"):
            prompts={"card":"اطلاعات کارت/پرداخت را بفرست:","support":"متن پشتیبانی را بفرست:",
                     "welcome":"پیام خوش‌آمد را بفرست:","channel":"لینک کانال را بفرست:",
                     "rules":"قوانین سفارش را بفرست:","broadcast":"متن پیام همگانی را بفرست:",
                     "coupon":"CODE | درصد تخفیف | حداکثر استفاده (اختیاری)",
                     "reward":"مبلغ پاداش هر دعوت را به تومان بفرست (برای خاموش‌کردن 0)."}
            await begin_input(q,context,action,prompts[action])
        elif action=="backup":
            try:
                # A consistent SQLite backup, not a raw copy of an open WAL database.
                backup_path=Path(DB_PATH+".backup")
                with sqlite3.connect(DB_PATH) as src, sqlite3.connect(str(backup_path)) as dst:
                    src.backup(dst)
                with open(backup_path,"rb") as f:
                    await q.message.reply_document(InputFile(f,filename="BOTVEX-database-backup.sqlite3"))
                backup_path.unlink(missing_ok=True)
            except Exception as e:
                log.exception("Backup failed")
                await q.message.reply_text(f"پشتیبان‌گیری ناموفق بود: {esc(e)}")


# ----------------------------- COMMANDS / APP ---------------------------------
async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.pop("admin_state",None)
    context.user_data.pop("await_coupon",None)
    context.user_data.pop("coupon_code",None)
    await say(update,"عملیات لغو شد.")


async def credit(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not admin(update.effective_user.id):
        await say(update,"⛔ دسترسی ندارید.");return
    if len(context.args)!=2 or not all(x.isdigit() for x in context.args):
        await say(update,"فرمت: /credit USER_ID AMOUNT");return
    uid,amount=map(int,context.args)
    with db() as c:
        c.execute("INSERT OR IGNORE INTO wallet(user_id,balance) VALUES(?,0)",(uid,))
        c.execute("UPDATE wallet SET balance=balance+? WHERE user_id=?",(amount,uid))
        c.execute("INSERT INTO wallet_transactions(user_id,amount,kind,note,created_at) VALUES(?,?,?,?,?)",
                  (uid,amount,"admin_credit","شارژ توسط مدیریت",utcnow()))
    await say(update,f"✅ کیف پول کاربر {uid} به مبلغ {money(amount)} شارژ شد.")
    await safe_send(context,uid,f"👛 کیف پول شما توسط مدیریت {money(amount)} شارژ شد.")


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    log.error("Unhandled exception",exc_info=context.error)
    if isinstance(update,Update) and update.effective_message:
        try:await update.effective_message.reply_text("خطای موقت رخ داد. دوباره تلاش کن.")
        except Exception:pass


def self_test():
    assert money(125000)=="125,000 تومان"
    assert esc("<test>&")=="&lt;test&gt;&amp;"
    init_db()
    with db() as c:
        assert c.execute("SELECT COUNT(*) FROM products").fetchone()[0]>=1
        assert c.execute("SELECT COUNT(*) FROM users").fetchone()[0]>=0
    print("BOTVEX self-test: PASS")


def main():
    if not TOKEN:
        raise SystemExit("ERROR: Set BOT_TOKEN in environment variables.")
    init_db()
    app=Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler("start",start))
    app.add_handler(CommandHandler("help",start))
    app.add_handler(CommandHandler("admin",admin_panel))
    app.add_handler(CommandHandler("cancel",cancel))
    app.add_handler(CommandHandler("credit",credit))
    app.add_handler(CallbackQueryHandler(callback))
    app.add_handler(MessageHandler(filters.PHOTO | filters.Document.ALL,receive_receipt))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND,text_router))
    app.add_error_handler(error_handler)
    log.info("%s starting | admins=%s | database=%s",SHOP_NAME,sorted(ADMIN_IDS),DB_PATH)
    app.run_polling(allowed_updates=Update.ALL_TYPES,drop_pending_updates=False)


if __name__=="__main__":
    if os.getenv("SELF_TEST")=="1":
        self_test()
    else:
        main()
