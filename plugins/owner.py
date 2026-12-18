# Owner-only maintenance commands: /resetall and /restart
import os
import sys
import time
import asyncio
import logging
from html import escape
from config import Config, temp
from database import db
from pyrogram import Client, filters
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton

log = logging.getLogger(__name__)
OWNERS = Config.BOT_OWNER_ID


# ===================== /resetall =====================
@Client.on_message(filters.command("resetall") & filters.user(OWNERS))
async def resetall(bot, message):
    try:
        total, _ = await db.total_users_bots_count()
    except Exception as e:
        return await message.reply_text(f"❌ <b>Database error:</b> <code>{escape(type(e).__name__)}: {escape(str(e))[:300]}</code>")
    await message.reply_text(
        f"<b>⚠️ Reset the settings of ALL {total} users to default?</b>\n\n"
        "Caption, filters, size limit, extension, keywords, buttons and duplicate-DB are cleared.\n"
        "Channels and added bots are <b>not</b> removed.",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("✅ Yes, reset all", callback_data="resetall#yes"),
            InlineKeyboardButton("❌ Cancel", callback_data="resetall#no"),
        ]]))


@Client.on_callback_query(filters.regex(r"^resetall#") & filters.user(OWNERS))
async def resetall_confirm(bot, query):
    if query.data.endswith("#no"):
        return await query.message.edit("Cancelled. Nothing was changed.")
    await query.message.edit("<b>Processing...</b>")
    try:
        default = await db.get_configs(0)        # a user id that does not exist -> pure defaults
        default["db_uri"] = None
        result = await db.reset_all_configs(default)   # ONE database call, no per-user loop
        temp.CONFIGS.clear()
        text = (f"✅ <b>Done.</b>\n\nUsers found: {result.matched_count}\n"
                f"Settings reset: {result.modified_count}")
    except Exception as e:
        log.exception("resetall failed")
        text = f"❌ <b>Failed:</b> <code>{escape(type(e).__name__)}: {escape(str(e))[:300]}</code>"
    await query.message.edit(text)


# ===================== /restart =====================
@Client.on_message(filters.private & filters.command("restart") & filters.user(OWNERS))
async def restart(client, message):
    """
    /restart        restart the bot process in place
    /restart hard   exit the process so Docker / Koyeb / Render / Heroku starts a fresh
                    container (this also reloads changed environment variables)
    The message is edited to "restarted successfully" by the NEW process once it is really
    back online, so it can no longer claim success before it happened.
    """
    hard = len(message.command) > 1 and message.command[1].lower() in ("hard", "full", "exit")
    msg = await message.reply_text(
        "<i>♻️ Restarting... I will edit this message when I am back online.</i>")
    try:
        await db.set_restart_marker(msg.chat.id, msg.id, hard)
    except Exception:
        log.exception("could not store restart marker")
    await asyncio.sleep(1)
    if hard:
        log.warning("Hard restart requested - exiting so the host starts a fresh process")
        os._exit(1)
    log.warning("Restarting process in place")
    os.execl(sys.executable, sys.executable, *sys.argv)
