# /broadcast - owner only
#   reply to any message with /broadcast        -> copies that message to every user
#   /broadcast your text here                   -> sends the text to every user
import asyncio
import time
import datetime
import logging
from html import escape
from database import db
from config import Config
from pyrogram import Client, filters
from pyrogram.errors import FloodWait, InputUserDeactivated, UserIsBlocked, PeerIdInvalid

log = logging.getLogger(__name__)
SEND_DELAY = 0.06          # ~16 messages/second, safely under Telegram's limit
EDIT_EVERY = 3             # seconds between progress edits (avoids FloodWait on the status message)

HINTS = {
    "PeerIdInvalid": "this user never started the bot (or the DB id is wrong)",
    "UserIsBlocked": "user blocked the bot",
    "InputUserDeactivated": "account deleted",
}


def _wait_seconds(e):
    """FloodWait seconds on every pyrogram/pyrofork version (.value now, .x before)."""
    return int(getattr(e, "value", None) or getattr(e, "x", None) or 5)


async def _safe_edit(msg, text):
    try:
        await msg.edit(text)
    except FloodWait as e:
        await asyncio.sleep(min(_wait_seconds(e), 5))
    except Exception:
        pass                       # e.g. MessageNotModified - never let a status edit kill the job


async def send_one(bot, user_id, source, text):
    """Returns (ok, reason). Retries after FloodWait; never raises."""
    for _ in range(5):
        try:
            if source is not None:
                await source.copy(chat_id=user_id)
            else:
                await bot.send_message(user_id, text)
            return True, ""
        except FloodWait as e:
            await asyncio.sleep(_wait_seconds(e) + 1)
        except InputUserDeactivated:
            await db.delete_user(int(user_id))
            return False, "InputUserDeactivated"
        except UserIsBlocked:
            return False, "UserIsBlocked"
        except PeerIdInvalid:
            return False, "PeerIdInvalid"
        except Exception as e:
            return False, f"{type(e).__name__}: {str(e)[:80]}"
    return False, "FloodWait (gave up)"


@Client.on_message(filters.command("broadcast") & filters.user(Config.BOT_OWNER_ID))
async def broadcast(bot, message):
    source = message.reply_to_message
    text = ""
    if not source:
        parts = (message.text or message.caption or "").split(None, 1)
        text = parts[1].strip() if len(parts) > 1 else ""
        if not text:
            return await message.reply_text(
                "<b>How to broadcast</b>\n\n"
                "• Reply to any message with <code>/broadcast</code>\n"
                "• or send <code>/broadcast your text</code>")
    sts = await message.reply_text("<i>Broadcasting your message...</i>")
    try:
        total_users, _ = await db.total_users_bots_count()
        if not total_users:
            return await _safe_edit(sts, "No users in the database yet - nobody has started the bot.")
        start = time.time()
        counts = {"success": 0, "blocked": 0, "deleted": 0, "failed": 0}
        reasons = {}
        done, last_edit = 0, 0.0
        users = await db.get_all_users()
        async for user in users:
            uid = user.get("id")
            if uid is None:
                continue
            ok, why = await send_one(bot, int(uid), source, text)
            done += 1
            if ok:
                counts["success"] += 1
            else:
                key = {"UserIsBlocked": "blocked", "InputUserDeactivated": "deleted"}.get(why, "failed")
                counts[key] += 1
                reasons[why] = reasons.get(why, 0) + 1
            await asyncio.sleep(SEND_DELAY)
            if time.time() - last_edit >= EDIT_EVERY:
                last_edit = time.time()
                await _safe_edit(sts, f"<b>Broadcast in progress...</b>\n\nCompleted: {done} / {total_users}\nSuccess: {counts['success']}")
        took = datetime.timedelta(seconds=int(time.time() - start))
        report = (f"<b>✅ Broadcast completed</b> in {took}\n\nTotal users: {total_users}\nSent: {counts['success']}\n"
                  f"Blocked: {counts['blocked']}\nDeleted accounts: {counts['deleted']}\nFailed: {counts['failed']}")
        if reasons:
            report += "\n\n<b>Why some were not sent:</b>"
            for why, n in sorted(reasons.items(), key=lambda kv: -kv[1])[:6]:
                hint = HINTS.get(why.split(":")[0], "")
                report += f"\n• {n} × <code>{escape(why)}</code>" + (f" - {hint}" if hint else "")
        await _safe_edit(sts, report)
    except Exception as e:                       # never fail silently
        log.exception("broadcast failed")
        await _safe_edit(sts, f"❌ <b>Broadcast stopped:</b> <code>{escape(type(e).__name__)}: {escape(str(e))[:300]}</code>")
