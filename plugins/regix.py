import re
import os
import sys 
import math
import time
import asyncio 
import logging
import json
import tempfile
from .utils import STS
from database import db 
from .test import CLIENT , start_clone_bot
from config import Config, temp
from translation import Translation
import mediainfo
import containers
import html as _html
from pyrogram import Client, filters 
#from pyropatch.utils import unpack_new_file_id
from pyrogram.errors import FloodWait, MessageNotModified, RPCError
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup, CallbackQuery, Message 

CLIENT = CLIENT()
logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)
TEXT = Translation.TEXT1

@Client.on_callback_query(filters.regex(r'^start_public'))
async def pub_(bot, message):
    user = message.from_user.id
    temp.CANCEL[user] = False
    parts = message.data.split("_", 2)
    if len(parts) < 3:
        return await message.answer("Invalid forwarding request.", show_alert=True)
    frwd_id = parts[2]
    if temp.lock.get(user) and str(temp.lock.get(user)) == "True":
        return await message.answer("please wait until previous task complete", show_alert=True)
    sts = STS(frwd_id)
    if not sts.verify():
        await sts.load()
    if not sts.verify():
        await message.answer("your are clicking on my old button", show_alert=True)
        return await message.message.delete()
    i = sts.get(full=True)
    if i.TO in temp.IS_FRWD_CHAT or temp.lock.get(user):
        return await message.answer("In Target chat a task is progressing. please wait until task complete", show_alert=True)

    temp.lock[user] = True
    try:
        await message.message.edit("<b>Starting forwarding...</b>", reply_markup=None)
    except Exception:
        pass

    task = asyncio.create_task(run_forwarding(bot, user, frwd_id, message.message, sts, resume=False))
    temp.FORWARD_TASKS[user] = task
    return await message.answer()


async def run_forwarding(bot, user, frwd_id, m, sts, resume=False):
    """Run a forwarding job, optionally restoring it after a bot restart."""
    temp.CANCEL[user] = False
    i = sts.get(full=True)
    _bot, caption, forward_tag, data, protect, button = await sts.get_data(user, sts.get("account_id"))
    disabled_filters = set(data.get('filters') or [])
    keywords = [str(x).lower() for x in (data.get('keywords') or []) if str(x).strip()]
    extensions = [str(x).lower().lstrip('.') for x in (data.get('extensions') or []) if str(x).strip()]
    media_size = data.get('media_size')
    skip_duplicate = bool(data.get('skip_duplicate'))
    seen_media = set()

    if not _bot:
        if not resume:
            return await msg_edit(m, "<b>You didn't added any bot. Please add a bot using /settings !</b>", wait=True)
        await db.rmve_frwd(user)
        return

    try:
        account_id = sts.get("account_id") or _bot.get("id")
        client = await start_clone_bot(CLIENT.client(_bot, name=f"FORWARD_{user}_{account_id}"))
    except Exception as e:
        logger.exception("Unable to start forwarding client")
        temp.lock[user] = False
        temp.FORWARD_TASKS.pop(user, None)
        if not resume:
            return await msg_edit(m, f"<b>Unable to start forwarding client.</b>", wait=True)
        return

    try:
        # On a fresh start this is the normal verification flow. On resume the
        # old progress message is kept intact and only its progress is edited.
        if not resume:
            await send(client, user, Translation.FORWARDING_STARTED)
            await msg_edit(m, "<b>verifying your data's, please wait..</b>")
            try:
                await client.get_messages(sts.get("FROM"), sts.get("limit"))
            except Exception:
                await msg_edit(m, f"**Source chat may be a private channel / group. Use userbot (user must be member over there) or if Make Your [Bot](t.me/{_bot['username']}) an admin over there**", retry_btn(frwd_id), True)
                return await stop(client, user, remove_job=True)
            try:
                k = await client.send_message(i.TO, "Testing")
                await k.delete()
            except Exception:
                await msg_edit(m, f"**Please Make Your [UserBot / Bot](t.me/{_bot['username']}) Admin In Target Channel With Full Permissions**", retry_btn(frwd_id), True)
                return await stop(client, user, remove_job=True)
            temp.forwardings += 1
            temp.IS_FRWD_CHAT.append(i.TO)
            temp.lock[user] = True
            sts.add(time=True)
            # Store the exact existing progress message so restart can reuse it.
            await db.add_frwd(user, frwd_id, {
                'message_id': m.id,
                'message_chat_id': user,
                'state': dict(sts.data[sts.id]),
            })
            await msg_edit(m, "<b>Processing...</b>")
        else:
            # Recreate only the in-memory state needed by the existing status UI.
            temp.forwardings += 1
            if i.TO not in temp.IS_FRWD_CHAT:
                temp.IS_FRWD_CHAT.append(i.TO)
            temp.lock[user] = True
            await msg_edit(m, "<b>Processing...</b>")

        sleep = 1 if _bot['is_bot'] else 10
        MSG = []
        pling = 0
        warned_probe = False
        async def mark_pending_skipped():
            nonlocal MSG
            if MSG:
                sts.add('skip', len(MSG))
                MSG = []
                await sts.persist(user)
        await edit(m, 'Progressing', 10, sts)
        total = int(sts.get('total') or 0)
        fetched = int(sts.get('fetched') or 0)
        remaining = max(0, total - fetched)
        if remaining <= 0:
            await finish_job(client, user, m, sts)
            return

        source_chat = sts.get('FROM')
        start_id = int(sts.get('skip') or 0) + 1
        end_id = int(sts.get('limit') or 0)
        batch_size = 100

        # Read the exact message-id range directly. This avoids Pyrogram's
        # iterator getting stuck on very large Telegram message IDs.
        for batch_start in range(start_id, end_id + 1, batch_size):
            if await is_cancelled(client, user, m, sts):
                await mark_pending_skipped()
                return

            batch_end = min(batch_start + batch_size - 1, end_id)
            message_ids = list(range(batch_start, batch_end + 1))

            try:
                messages = await asyncio.wait_for(
                    client.get_messages(source_chat, message_ids),
                    timeout=30
                )
            except asyncio.TimeoutError:
                if await is_cancelled(client, user, m, sts):
                    return
                await msg_edit(m, "<b>Telegram is taking too long to read the source messages. Retrying...</b>")
                try:
                    messages = await asyncio.wait_for(
                        client.get_messages(source_chat, message_ids),
                        timeout=30
                    )
                except asyncio.TimeoutError:
                    raise RuntimeError("Timed out while reading source messages")

            if not isinstance(messages, (list, tuple)):
                messages = [messages]

            for message in messages:
                if await is_cancelled(client, user, m, sts):
                    await mark_pending_skipped()
                    return

                pling += 1
                sts.add('fetched')
                await sts.persist(user)

                if message is None or getattr(message, 'empty', False) or getattr(message, 'service', False):
                    sts.add('deleted')
                    await sts.persist(user)
                    continue

                if not should_forward_message(message, disabled_filters, keywords=keywords,
                                              extensions=extensions, media_size=media_size):
                    sts.add('filtered')
                    await sts.persist(user)
                    continue

                if skip_duplicate:
                    file_id = get_message_file_id(message)
                    if file_id:
                        if file_id in seen_media:
                            sts.add('duplicate')
                            await sts.persist(user)
                            continue
                        seen_media.add(file_id)

                if forward_tag:
                    MSG.append(message.id)
                    remaining_to_process = sts.get('total') - sts.get('fetched')
                    if len(MSG) >= 100 or remaining_to_process <= 100:
                        await forward(client, MSG, m, sts, protect)
                        sts.add('total_files', len(MSG))
                        await sts.persist(user)
                        MSG = []
                else:
                    new_caption = await custom_caption(client, message, caption)
                    if PROBE_STATE.get("fail") and not warned_probe:
                        warned_probe = True
                        await send(client, user, "<b>⚠️ Auto-caption could not read this video's tracks (audio/subtitle/quality).</b>\n<code>%s</code>" % _html.escape(PROBE_STATE["fail"][:900]))
                    details = {
                        "msg_id": message.id,
                        "media": media(message),
                        "caption": new_caption,
                        'button': button,
                        "protect": protect
                    }
                    await copy(client, details, m, sts)
                    sts.add('total_files')
                    await sts.persist(user)
                    await asyncio.sleep(sleep)

                if pling % 10 == 0 or sts.get('fetched') == sts.get('total'):
                    await edit(m, 'Progressing', 10, sts)

        if MSG:
            if await is_cancelled(client, user, m, sts):
                await mark_pending_skipped()
                return
            await forward(client, MSG, m, sts, protect)
            sts.add('total_files', len(MSG))
            await sts.persist(user)
        await finish_job(client, user, m, sts)
    except asyncio.CancelledError:
        temp.CANCEL[user] = True
        # Count already-fetched but not-yet-sent batched messages as skipped.
        try:
            if MSG:
                sts.add('skip', len(MSG))
                await sts.persist(user)
                MSG = []
        except Exception:
            pass
        # Release the target-chat reservation as well as the user's task lock.
        # Otherwise a cancelled task can block the next task for this target.
        try:
            if sts.TO in temp.IS_FRWD_CHAT:
                temp.IS_FRWD_CHAT.remove(sts.TO)
        except (ValueError, AttributeError):
            pass
        try:
            await edit(m, "Cancelled", "cancelled", sts)
        except Exception:
            pass
        try:
            await send(client, user, "<b>❌ Forwarding Process Cancelled</b>")
        except Exception:
            pass
        await stop(client, user, remove_job=True)
        raise
    except Exception:
        logger.exception("Forwarding job failed for user %s", user)
        await safe_edit_progress(m, sts)
        await stop(client, user, remove_job=False)
    finally:
        task = temp.FORWARD_TASKS.get(user)
        if task is asyncio.current_task():
            temp.FORWARD_TASKS.pop(user, None)


async def resume_forwardings(bot):
    """Restore persisted jobs after startup without sending restart messages."""
    cursor = await db.get_all_frwd()
    async for job in cursor:
        try:
            user = int(job['user_id'])
            frwd_id = str(job.get('forward_id') or '')
            state = job.get('state') or {}
            message_id = job.get('message_id')
            message_chat_id = job.get('message_chat_id', user)
            if not frwd_id or not message_id or not state:
                # Old records from the pre-resume version cannot be safely resumed.
                await db.rmve_frwd(user)
                continue
            sts = STS(frwd_id)
            sts.data[frwd_id] = state
            sts.get(full=True)
            try:
                m = await bot.get_messages(message_chat_id, int(message_id))
            except Exception:
                await db.rmve_frwd(user)
                continue
            if not m:
                await db.rmve_frwd(user)
                continue
            if temp.lock.get(user):
                continue
            asyncio.create_task(run_forwarding(bot, user, frwd_id, m, sts, resume=True))
        except Exception:
            logger.exception("Could not restore a forwarding job")


async def safe_edit_progress(m, sts):
    try:
        await edit(m, 'Progressing', 10, sts)
    except Exception:
        pass


async def finish_job(client, user, m, sts):
    try:
        if sts.TO in temp.IS_FRWD_CHAT:
            temp.IS_FRWD_CHAT.remove(sts.TO)
    except ValueError:
        pass
    except Exception:
        pass
    await send(client, user, "<b>🎉 ғᴏʀᴡᴀʀᴅɪɴɢ ᴄᴏᴍᴘʟᴇᴛᴇᴅ</b>")
    await edit(m, 'Completed', "completed", sts)
    await stop(client, user, remove_job=True)


async def copy(bot, msg, m, sts):
   try:
     await bot.copy_message(
           chat_id=sts.get('TO'),
           from_chat_id=sts.get('FROM'),
           message_id=msg.get("msg_id"),
           caption=msg.get("caption"),
           reply_markup=msg.get('button'),
           protect_content=msg.get("protect"))
   except FloodWait as e:
     await edit(m, 'Progressing', e.value, sts)
     await asyncio.sleep(e.value)
     await edit(m, 'Progressing', 10, sts)
     await copy(bot, msg, m, sts)
   except Exception as e:
     logger.exception("Message copy failed: %s", e)
     sts.add('deleted')

        
async def forward(bot, msg, m, sts, protect):
   try:                             
     await bot.forward_messages(
           chat_id=sts.get('TO'),
           from_chat_id=sts.get('FROM'), 
           protect_content=protect,
           message_ids=msg)
   except FloodWait as e:
     await edit(m, 'Progressing', e.value, sts)
     await asyncio.sleep(e.value)
     await edit(m, 'Progressing', 10, sts)
     await forward(bot, msg, m, sts, protect)

PROGRESS = """
📈 Percetage: {0} %

♻️ Feched: {1}

♻️ Fowarded: {2}

♻️ Remaining: {3}

♻️ Stataus: {4}

⏳️ ETA: {5}

My Developer @Ajaytrams
"""

async def msg_edit(msg, text, button=None, wait=None):
    try:
        return await msg.edit(text, reply_markup=button)
    except MessageNotModified:
        pass 
    except FloodWait as e:
        if wait:
           await asyncio.sleep(e.value)
           return await msg_edit(msg, text, button, wait)
        
async def edit(msg, title, status, sts):
   i = sts.get(full=True)
   status = 'Forwarding' if status == 10 else f"Sleeping {status} s" if str(status).isnumeric() else status
   percentage = "{:.0f}".format(float(i.fetched)*100/float(i.total)) if int(i.total or 0) > 0 else "100"
   
   now = time.time()
   diff = int(now - i.start)
   speed = sts.divide(i.fetched, diff)
   elapsed_time = round(diff) * 1000
   time_to_completion = round(sts.divide(i.total - i.fetched, int(speed))) * 1000
   estimated_total_time = elapsed_time + time_to_completion  
   progress = "▰{0}{1}".format(
       ''.join(["▰" for i in range(math.floor(int(percentage) * 15/ 100))]),
       ''.join(["▱" for i in range(15 - math.floor(int(percentage) * 15 / 100))]))
   button = [[InlineKeyboardButton(f'{progress}', callback_data=f'fwrdstatus#{status}#{estimated_total_time}#{percentage}#{i.id}')]]
   estimated_total_time = TimeFormatter(milliseconds=estimated_total_time)
   estimated_total_time = estimated_total_time if estimated_total_time != '' else '0 s'

   text = TEXT.format(i.fetched, i.total_files, i.duplicate, i.deleted, i.skip, status, percentage, estimated_total_time, status)
   if status in ["cancelled", "completed"]:
      button.append(
         [InlineKeyboardButton('Support', url='https://t.me/+51tKt2LkwF9hN2U1'),
         InlineKeyboardButton('Updates', url='https://t.me/Aj_Flix_Hub')]
         )
   else:
      button.append([InlineKeyboardButton('• ᴄᴀɴᴄᴇʟ', 'terminate_frwd')])
   await msg_edit(msg, text, InlineKeyboardMarkup(button))
   
async def is_cancelled(client, user, msg, sts):
   if temp.CANCEL.get(user) == True:
      try:
         if sts.TO in temp.IS_FRWD_CHAT:
            temp.IS_FRWD_CHAT.remove(sts.TO)
      except (ValueError, AttributeError):
         pass
      await edit(msg, "Cancelled", "cancelled", sts)
      await send(client, user, "<b>❌ Forwarding Process Cancelled</b>")
      await stop(client, user, remove_job=True)
      return True
   return False

async def stop(client, user, remove_job=True):
   try:
      await client.stop()
   except Exception:
      pass
   if remove_job:
      await db.rmve_frwd(user)
   try:
      if temp.forwardings > 0:
         temp.forwardings -= 1
   except Exception:
      pass
   temp.lock[user] = False

async def send(bot, user, text):
   try:
      await bot.send_message(user, text=text)
   except:
      pass 
     
def message_type(msg):
  """Return the setting key corresponding to a Telegram message."""
  if getattr(msg, "poll", None):
    return "poll"
  for key in ("text", "document", "video", "photo", "audio",
              "voice", "animation", "sticker"):
    if getattr(msg, key, None) is not None:
      return key
  return None


def get_message_file_id(msg):
  """Return a stable Telegram file id for duplicate detection."""
  for key in ("document", "video", "photo", "audio", "voice",
              "animation", "sticker"):
    obj = getattr(msg, key, None)
    if obj is None:
      continue
    if key == "photo" and isinstance(obj, (list, tuple)):
      obj = obj[-1] if obj else None
    file_id = getattr(obj, "file_unique_id", None) or getattr(obj, "file_id", None)
    if file_id:
      return file_id
  return None


def should_forward_message(msg, disabled_filters, keywords=None,
                           extensions=None, media_size=None):
  """
  Check every forwarding filter.
  disabled_filters contains keys that are OFF in Settings.
  """
  msg_type = message_type(msg)

  # Known message types are controlled by the matching toggle.
  if msg_type in disabled_filters:
    return False

  # If a media type is configured but Telegram returned an unknown type,
  # don't accidentally treat it as an enabled file type.
  if msg_type is None:
    return False

  # Keyword/extension/size settings apply to files/media with a filename.
  media_obj = None
  for key in ("document", "video", "audio", "voice", "animation", "photo"):
    obj = getattr(msg, key, None)
    if obj is not None:
      if key == "photo" and isinstance(obj, (list, tuple)):
        obj = obj[-1] if obj else None
      media_obj = obj
      break

  if media_obj is not None:
    file_name = str(getattr(media_obj, "file_name", "") or "")
    lower_name = file_name.lower()

    if keywords and not any(word in lower_name for word in keywords):
      return False

    if extensions:
      ext = lower_name.rsplit(".", 1)[-1] if "." in lower_name else ""
      if ext in extensions:
        return False

    if media_size and getattr(media_obj, "file_size", None) is not None:
      limit_mb, mode = media_size
      try:
        limit_bytes = float(limit_mb) * 1024 * 1024
        size_bytes = float(media_obj.file_size)
        if mode is True and size_bytes <= limit_bytes:
          return False
        if mode is False and size_bytes >= limit_bytes:
          return False
        if mode is None and size_bytes != limit_bytes:
          return False
      except (TypeError, ValueError):
        pass

  return True


LANG_MAP = {
  "tam": "Tamil", "eng": "English", "hin": "Hindi", "tel": "Telugu", "mal": "Malayalam",
  "kan": "Kannada", "ben": "Bengali", "mar": "Marathi", "pun": "Punjabi", "kor": "Korean",
  "jap": "Japanese", "jpn": "Japanese", "chi": "Chinese", "zho": "Chinese", "spa": "Spanish",
  "fre": "French", "fra": "French", "ger": "German", "deu": "German", "rus": "Russian",
  "ara": "Arabic", "tha": "Thai", "urd": "Urdu", "ita": "Italian", "por": "Portuguese",
  "tur": "Turkish", "ind": "Indonesian", "vie": "Vietnamese",
}
LANG_WORDS = set(LANG_MAP.values()) | {"Multi"}

def _clean(text):
  return re.sub(r"\s+", " ", text).strip(" ,;|-")

def _labelled(plain, label):
  """Value of a 'Label : value' line - the SAME line only (an empty label stays empty)."""
  m = re.search(r"(?im)^[^\n]*?\b(?:" + label + r")[ \t]*[:：][ \t]*([^\n]*)", plain)
  return _clean(m.group(1)) if m else ""

def _audio_from_name(file_name):
  langs = []
  for group in re.findall(r"[\[(]([^\])]+)[\])]", file_name):
    for tok in re.split(r"[+,&/|]", group):
      tok = tok.strip()
      full = LANG_MAP.get(tok.lower()[:3], tok) if tok.lower()[:3] in LANG_MAP and len(tok) <= 3 else tok
      if full.capitalize() in LANG_WORDS or full in LANG_WORDS:
        full = full.capitalize()
        if full not in langs:
          langs.append(full)
  return ", ".join(langs)

class _SafeDict(dict):
  """Unknown {placeholders} stay as-is instead of raising KeyError."""
  def __missing__(self, key):
    return "{" + key + "}"



def caption_fields(msg):
  """Get the complete filename from the original caption when available."""
  media_obj = getattr(msg, msg.media.value, None) if msg.media else None
  file_name = str(getattr(media_obj, "file_name", "") or "")
  file_size = getattr(media_obj, "file_size", 0) or 0
  duration = getattr(media_obj, "duration", 0) or 0
  plain = msg.caption or ""
  html = msg.caption.html if msg.caption else ""

  # Prefer the full filename written in the first original caption line.
  # Read the complete filename from the first caption paragraph.
  first_paragraph = plain.split("\n\n", 1)[0]
  title_line = re.sub(r"\s+", " ", first_paragraph).strip(" -*_`\t\r\n")

  media_ext = re.compile(
      r"\.(mkv|mp4|avi|mov|m4v|webm|mp3|m4a|flac|pdf|zip|rar|7z)$",
      re.I
  )

  if title_line and media_ext.search(title_line):
      if len(title_line) > len(file_name):
          file_name = title_line
  title_line = title_line.strip(" -*_`")
  media_ext = re.compile(
      r"\.(mkv|mp4|avi|mov|m4v|webm|mp3|m4a|flac|pdf|zip|rar|7z)$",
      re.I
  )

  if title_line and media_ext.search(title_line):
    if len(title_line) > len(file_name):
      file_name = title_line

  name, _, ext = file_name.rpartition(".")
  if not name:
    name, ext = file_name, ""

  quality_pattern = (
      r"(?<![A-Za-z0-9])"
      r"(2160p|1440p|1080p|720p|576p|540p|480p|360p|240p|4k|uhd|fhd|hd)"
      r"(?![A-Za-z0-9])"
  )
  quality = re.search(quality_pattern, file_name, re.I) or re.search(quality_pattern, _labelled(plain, r"Quality"), re.I)
  year = re.search(r"\((19|20)\d{2}\)", file_name + "\n" + plain)
  year = year.group(0).strip("()") if year else ""
  episode = re.search(r"(S\d{1,2}\s*E\d{1,3}|E\d{1,3})", file_name, re.I)

  audio = _labelled(plain, r"Audios?") or _audio_from_name(file_name)
  subs = _labelled(plain, r"Sub(?:title)?s?")

  return {
    "filename": file_name,
    "name": name,
    "ext": ext,
    "size": get_size(file_size) if file_size else "",
    "quality": quality.group(1) if quality else "",
    "audio": audio or "",
    "subtitles": subs or "",
    "year": year,
    "episode": episode.group(1).upper().replace(" ", "") if episode else "",
    "duration": "%d:%02d" % divmod(int(duration), 60) if duration else "",
    "caption": html,
  }



# Metadata extraction from the actual media streams (FFprobe) lives in mediainfo.py
def _lang_name(code, tags=None):
    return mediainfo.lang_name(code, tags)

PROBE_HEAD_MB = int(os.environ.get("PROBE_HEAD_MB", "8"))          # MB read from the START of the file
PROBE_TAIL_MB = int(os.environ.get("PROBE_TAIL_MB", "4"))          # MB read from the END (mp4 'moov'); retried with 4x if too small
PROBE_FULL_MAX_MB = int(os.environ.get("PROBE_FULL_MAX_MB", "200"))  # last-resort full download limit
MIB = 1024 * 1024


def _fmt_duration(seconds):
    try:
        seconds = int(float(seconds))
    except (TypeError, ValueError):
        return ""
    if seconds <= 0:
        return ""
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


async def _ffprobe_json(path):
    """ffprobe output, even when it exits non-zero on a partially downloaded file."""
    proc = await asyncio.create_subprocess_exec(
        "ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", path,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=90)
    try:
        return json.loads(stdout.decode("utf-8", "replace") or "{}")
    except ValueError:
        return {}


_FFPROBE_MISSING_LOGGED = False


PREFER_FFPROBE = os.environ.get("PROBE_PREFER_FFPROBE", "0") == "1"


async def _analyze(path, notes, enrich=True):
    """
    Track info of a (partial) file. The built-in MKV/MP4 reader goes first - it is
    in-process and fast, and needs no ffmpeg. ffprobe is the fallback for anything
    it cannot read (set PROBE_PREFER_FFPROBE=1 to reverse the order).
    """
    global _FFPROBE_MISSING_LOGGED
    loop = asyncio.get_event_loop()

    async def builtin():
        got = await loop.run_in_executor(None, containers.parse, path) or {}
        if got.get("streams"):
            got["_parser"] = "built-in"
        return got

    async def ffprobe():
        try:
            got = await _ffprobe_json(path)
        except FileNotFoundError:
            if not _FFPROBE_MISSING_LOGGED:
                _FFPROBE_MISSING_LOGGED = True
                logger.warning("ffprobe not installed - only MKV/MP4 can be read (built-in reader)")
            return {}
        except Exception as e:
            notes.append(f"ffprobe error: {type(e).__name__}: {e}")
            return {}
        if got.get("streams"):
            got["_parser"] = "ffprobe"
        return got

    order = (ffprobe, builtin) if PREFER_FFPROBE else (builtin, ffprobe)
    info = {}
    for step in order:
        info = await step()
        if info.get("streams"):
            break
    if info.get("streams") and enrich:
        fixed = await loop.run_in_executor(None, _enrich_subtitles, path, info)
        if fixed:
            notes.append(f"subtitle language read from the subtitle text ({fixed} track(s))")
    return info


def _untagged_subs(info):
    return [s for s in info.get("streams", []) if s.get("codec_type") == "subtitle"
            and not mediainfo.lang_name(s.get("tags") or {})]


def _enrich_subtitles(path, info):
    """
    Subtitle tracks with no usable language tag/title get their language from the actual
    subtitle text; a clearly wrong tag (tagged English but the text is Tamil) is corrected.
    Only MKV text subtitles are readable this way. Files with many, fully tagged
    subtitle tracks (typical WEB-DL) are skipped for speed.
    """
    subs = [s for s in info.get("streams", []) if s.get("codec_type") == "subtitle"]
    if not subs:
        return 0
    if not _untagged_subs(info) and len(subs) > 3:
        return 0
    samples = containers.mkv_subtitle_samples(path)
    fixed = 0
    for i, st in enumerate(subs):
        text = samples.get(i)
        if not text:
            continue
        tags = st.setdefault("tags", {})
        current = mediainfo.lang_name(tags)
        detected = mediainfo.detect_text_language(text, tagged=bool(current))
        if not detected or detected == current:
            continue
        if current:
            tags["language"] = detected
            tags.pop("language_ietf", None)
        else:
            tags["language_detected"] = detected
        fixed += 1
    return fixed


async def _stream_to(client, msg, f, chunks, offset=0):
    async for chunk in client.stream_media(msg, limit=chunks, offset=offset):
        f.write(chunk)


async def _fetch_tail(client, msg, path, file_size, mb=None):
    """Download the LAST `mb` MB into a sparse copy of the file (mp4 'moov' at the end)."""
    mb = mb or PROBE_TAIL_MB
    total_chunks = -(-file_size // MIB)
    offset = max(0, total_chunks - mb)
    with open(path, "r+b") as f:
        f.truncate(file_size)                # sparse: the middle stays empty
        f.seek(offset * MIB)
        await _stream_to(client, msg, f, mb, offset=offset)


async def _collect_probe_info(client, msg, td, file_size, notes):
    """
    Read as little of the file as possible, as fast as possible:
      - fetch 1 MB, then 3 MB, then PROBE_HEAD_MB of the start, stopping at the first
        size where the track list is complete (usually the first MB);
      - an MP4 whose 'moov' is at the end is detected from the first MB and its last
        PROBE_TAIL_MB is fetched directly (no wasted head download);
      - ffprobe on what we have, then the whole file (small files only), as fallbacks.
    Every step is written to `notes`, so a failure always has a reason.
    """
    loop = asyncio.get_event_loop()
    path = os.path.join(td, "probe.bin")
    stages = sorted({x for x in (1, 3, PROBE_HEAD_MB) if 0 < x <= PROBE_HEAD_MB}) or [PROBE_HEAD_MB]
    info, done, layout = {}, 0, None
    try:
        for target in stages:
            with open(path, "ab" if done else "wb") as f:
                await _stream_to(client, msg, f, target - done, offset=done)
            got_all = os.path.getsize(path) < target * MIB       # whole (small) file already read
            done = target
            layout = await loop.run_in_executor(None, containers.mp4_layout, path)
            if layout == "tail":
                break
            info = await loop.run_in_executor(None, containers.parse, path) or {}
            if info.get("streams"):
                info["_parser"] = "built-in"
                more_text = ((info.get("format") or {}).get("format_name", "").startswith("matroska")
                             and _untagged_subs(info))
                if target == stages[-1] or got_all or not more_text:
                    break                                         # complete for our purposes
            if got_all:
                break

        if layout == "tail" and file_size > done * MIB:
            for mb in (PROBE_TAIL_MB, PROBE_TAIL_MB * 4):     # long films have a bigger moov
                await _fetch_tail(client, msg, path, file_size, mb)
                info = await loop.run_in_executor(None, containers.parse, path) or {}
                if info.get("streams"):
                    info["_parser"] = "built-in"
                    notes.append(f"mp4 track list is at the end of the file - read the last {mb} MB")
                    info["_mode"] = "head+tail"
                    return info

        if info.get("streams"):
            notes.append(f"track list read from the first {done} MB")
            info["_mode"] = "head"
            fixed = await loop.run_in_executor(None, _enrich_subtitles, path, info)
            if fixed:
                notes.append(f"subtitle language read from the subtitle text ({fixed} track(s))")
            return info

        # built-in reader could not read it (other container / odd file): try ffprobe
        info = await _analyze(path, notes)
        if info.get("streams"):
            notes.append(f"track list read from the first {done} MB with {info.get('_parser')}")
            info["_mode"] = "head"
            return info
        notes.append("no track info in the first %d MB" % done)

        if layout != "tail" and file_size > (done + PROBE_TAIL_MB) * MIB:
            await _fetch_tail(client, msg, path, file_size)
            info = await _analyze(path, notes)
            if info.get("streams"):
                notes.append(f"header+tail read ok (last {PROBE_TAIL_MB} MB)")
                info["_mode"] = "head+tail"
                return info
            notes.append("no track info in the last %d MB either" % PROBE_TAIL_MB)
    except Exception as e:
        notes.append(f"partial download failed: {type(e).__name__}: {e}")
        logger.warning("Partial probe failed", exc_info=True)

    if file_size and file_size > PROBE_FULL_MAX_MB * MIB:
        notes.append(f"file is {get_size(file_size)}; too big for full download (PROBE_FULL_MAX_MB={PROBE_FULL_MAX_MB})")
        return {}
    downloaded = await client.download_media(msg, file_name=td + os.sep)
    if not downloaded or not os.path.isfile(downloaded):
        notes.append("full download returned nothing")
        return {}
    info = await _analyze(downloaded, notes)
    notes.append("full download ok" if info.get("streams") else "could not read the full file either")
    info["_mode"] = "full"
    return info


async def probe_details(client, msg):
    """Returns (summary_dict, raw_streams, notes). Never raises."""
    notes = []
    try:
        media_obj = getattr(msg, msg.media.value, None) if msg.media else None
        file_size = int(getattr(media_obj, "file_size", 0) or 0)
        with tempfile.TemporaryDirectory(prefix="botprobe_") as td:
            info = await _collect_probe_info(client, msg, td, file_size, notes)
        if not info.get("streams"):
            return {}, [], notes
        notes.append("tracks read with: " + info.get("_parser", "?"))
        return mediainfo.summarize(info, info.get("_mode", "full")), info.get("streams", []), notes
    except Exception as e:
        notes.append(f"probe error: {type(e).__name__}: {e}")
        logger.exception("FFprobe metadata extraction failed")
    return {}, [], notes


PROBE_STATE = {"fail": None}


_PROBE_CACHE = {}
_PROBE_CACHE_MAX = 1000


async def _probe_media(client, msg):
    media_obj = getattr(msg, msg.media.value, None) if msg.media else None
    key = getattr(media_obj, "file_unique_id", None)
    if key and key in _PROBE_CACHE:
        PROBE_STATE["fail"] = None
        return dict(_PROBE_CACHE[key])
    summary, _streams, notes = await probe_details(client, msg)
    PROBE_STATE["fail"] = None if summary else ("; ".join(notes) or "unknown reason")
    logger.info("[caption] %s -> %s | %s", getattr(msg, "id", "?"),
                {k: summary.get(k) for k in ("quality", "audio", "subtitles")} if summary else "NO METADATA",
                "; ".join(notes))
    if key and summary:
        if len(_PROBE_CACHE) >= _PROBE_CACHE_MAX:
            _PROBE_CACHE.pop(next(iter(_PROBE_CACHE)))
        _PROBE_CACHE[key] = dict(summary)
    return summary


def _clean_media_title(filename):
    """Clean release noise while retaining the full movie/episode title."""
    stem = os.path.splitext(str(filename or ""))[0]
    stem = re.sub(r"^@[A-Za-z0-9_]{2,}\s*", "", stem)
    # Remove known uploader suffixes and bracketed language/technical tags.
    stem = re.sub(r"-[A-Za-z0-9_]{3,}(?:Bot|TV|Team)$", "", stem, flags=re.I)
    stem = re.sub(r"\[[^\]]*\]", " ", stem)
    noise = (
        r"2160p|1440p|1080p|720p|576p|540p|480p|360p|240p|4K|UHD|FHD|HD|"
        r"WEB[- ]?DL|WEBRip|HDRip|BR[- ]?Rip|BluRay|BDRip|DVDRip|CAMRip|"
        r"x264|x265|HEVC|H\.?264|H\.?265|AAC(?:\d(?:\.\d)?(?:\.\d)?)?|"
        r"AC3|DDP|DTS|ESub|E-Sub|EngSub|MSub|MultiSub|HS|AMZN|NF|DSNP|"
        r"Tamil|Telugu|Malayalam|Hindi|Kannada|English|Multi|Dub|Sub|TRUE|"
        r"Tam|Tel|Mal|Hin|Kan|Eng|\d+(?:\.\d+)?\s*(?:MB|GB)"
    )
    stem = re.sub(r"\b(?:" + noise + r")\b", " ", stem, flags=re.I)
    stem = re.sub(r"[._]+", " ", stem)
    stem = re.sub(r"\s*[-–]+\s*$", "", stem)
    return _clean(stem)

CAPTION_LIMIT = 1024

def _compact_caption(fields):
  """Last-resort template overflow fallback: still contains the key metadata."""
  return mediainfo.build_default_caption(fields, "")


_BLANK_WORDS = {"unknown", "n/a", "na", "none", "nil", "null", "-", "--", "not available", "no"}


def _blank(value):
  """'Unknown' / 'N/A' / 'None' mean 'nothing to show'."""
  v = str(value or "").strip()
  return "" if v.lower() in _BLANK_WORDS else v


def _render_template(template, values):
  """
  Fill the template. Every line stays: when a filling is empty (no subtitles, language
  unknown ...) only the value is blank, e.g. '📜 Subtitles :'.
  """
  return template.format_map(_SafeDict(values))


_TEXT_FIELDS = ("filename", "name", "title")


async def _custom_caption(client, msg, caption):
  if msg.media and (msg.video or msg.document or msg.audio or msg.photo):
    fields = caption_fields(msg)
    full_filename = fields.get("filename", "")
    media_obj = getattr(msg, msg.media.value, None)
    tg_duration = getattr(media_obj, "duration", 0) or 0
    defaults = {k: "" for k in ("resolution", "video_codec", "audio_codec", "video_info", "fps",
                                "hdr", "bit_depth", "audio_count", "sub_count", "meta_title")}
    fields.update(defaults)
    fields["audio_detail"] = fields["subtitle_detail"] = ""

    # languages written in the file name, e.g. [Tam + Tel + Hin] (never the "Multi"/"Dual" words)
    name_langs = [x.strip() for x in str(_audio_from_name(full_filename) or "").split(",")
                  if x.strip() and x.strip() not in ("Multi", "Dual", "Unknown")]
    name_quality = fields.get("quality", "")

    # Read the REAL tracks from the video (works even if the file name says nothing).
    probe = {}
    if msg.video or msg.document:
      probe = await _probe_media(client, msg)

    if probe:
      for key, value in probe.items():
        if key in ("audio", "subtitles", "audio_detail", "subtitle_detail"):
          fields[key] = value or ""              # what the video really has - empty if nothing
        elif value not in (None, ""):
          fields[key] = value
      if not probe.get("quality"):
        fields["quality"] = name_quality         # no picture stream: use the name if it has one
      if not probe.get("audio") and name_langs:
        # the audio tracks carry no language tag/title: the file name tells us
        # (e.g. [Tam + Tel + Hin], [Japanese]; the words Multi/Dual are ignored)
        fields["audio"] = fields["audio_detail"] = ", ".join(name_langs)
    else:
      fields["audio"] = ", ".join(name_langs) or _blank(fields.get("audio"))
      fields["subtitles"] = _blank(fields.get("subtitles"))
      fields["quality"] = name_quality
    for key in ("quality", "audio", "subtitles"):
      fields[key] = _blank(fields.get(key))
    if not fields["audio_detail"]:
      fields["audio_detail"] = fields["audio"]
    if not fields["subtitle_detail"]:
      fields["subtitle_detail"] = fields["subtitles"]

    fields["duration"] = _fmt_duration(tg_duration or probe.get("probe_duration") or 0) or fields.get("duration", "")

    ext = fields.get("ext", "")
    clean = _clean_media_title(full_filename)
    fields["title"] = clean
    fields["filename"] = full_filename
    fields["name"] = full_filename[: -(len(ext) + 1)] if ext and full_filename.lower().endswith("." + ext.lower()) else full_filename
    # Full title: the whole file name (nothing stripped). Dots/underscores become
    # spaces only when the name has no spaces. A meaningless name (video123,
    # IMG_2034) falls back to the title stored inside the video.
    stem = fields["name"]
    pretty = re.sub(r"\s+", " ", re.sub(r"[._]+", " ", stem)).strip() if " " not in stem else stem
    fields["display_title"] = mediainfo.pick_title(pretty, probe.get("meta_title", ""))

    if caption:
      safe = dict(fields)
      for k in _TEXT_FIELDS:
        safe[k] = mediainfo.esc(fields.get(k, ""))
      try:
        text = _render_template(caption, safe)
        if len(text) > CAPTION_LIMIT:
          safe["caption"] = ""
          text = _render_template(caption, safe)
        if len(text) > CAPTION_LIMIT:
          text = _compact_caption(fields)
        return text
      except (ValueError, IndexError):
        return caption
    # No template: build the automatic caption from the video's metadata.
    original = msg.caption.html if msg.caption else ""
    return mediainfo.build_default_caption(fields, original, CAPTION_LIMIT)
  return None

async def custom_caption(client, msg, caption):
  """Never lets a caption problem stop a forwarding job."""
  try:
    return await _custom_caption(client, msg, caption)
  except Exception:
    logger.exception("custom_caption failed; keeping the original caption")
    try:
      return msg.caption.html if msg.caption else None
    except Exception:
      return None

def get_size(size):
  """
  Same numbers the Telegram app shows under a file: KB = bytes/1024, MB = bytes/1024^2,
  and from 1000 MB upwards GB = (whole MB)/1000 (so 2.79e9 bytes -> '2.66 GB', as in Telegram).
  """
  size = float(size)
  if size < 1024:
    return "%d Bytes" % size
  if size < 1024 * 1024:
    return "%.2f KB" % (size / 1024.0)
  mb = size / (1024.0 * 1024.0)
  if mb < 1000:
    return "%.2f MB" % mb
  return "%.2f GB" % (int(mb) / 1000.0)

def media(msg):
  if msg.media:
     media = getattr(msg, msg.media.value, None)
     if media:
        return getattr(media, 'file_id', None)
  return None 

def TimeFormatter(milliseconds: int) -> str:
    seconds, milliseconds = divmod(int(milliseconds), 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    tmp = ((str(days) + "d, ") if days else "") + \
        ((str(hours) + "h, ") if hours else "") + \
        ((str(minutes) + "m, ") if minutes else "") + \
        ((str(seconds) + "s, ") if seconds else "") + \
        ((str(milliseconds) + "ms, ") if milliseconds else "")
    return tmp[:-2]

def retry_btn(id):
    return InlineKeyboardMarkup([[InlineKeyboardButton('♻️ RETRY ♻️', f"start_public_{id}")]])

@Client.on_callback_query(filters.regex(r'^terminate_frwd$'))
async def terminate_frwding(bot, m):
    user_id = m.from_user.id
    temp.CANCEL[user_id] = True
    await m.answer("Cancel requested; the current message will finish first.", show_alert=False)
          
@Client.on_callback_query(filters.regex(r'^fwrdstatus'))
async def status_msg(bot, msg):
    try:
       parts = msg.data.split("#")
       if len(parts) != 5:
          return await msg.answer("Status is temporarily unavailable.", show_alert=True)
       _, status, est_time, percentage, frwd_id = parts
       sts = STS(frwd_id)
       if not sts.verify():
          await sts.load()
       if not sts.verify():
          return await msg.answer("Status is temporarily unavailable.", show_alert=True)
       fetched = int(sts.get('fetched') or 0)
       forwarded = int(sts.get('total_files') or 0)
       remaining = max(0, int(sts.get('total') or fetched) - fetched)
       est_time = TimeFormatter(milliseconds=est_time)
       est_time = est_time if (est_time != '' or status not in ['completed', 'cancelled']) else '0 s'
       return await msg.answer(PROGRESS.format(percentage, fetched, forwarded, remaining, status, est_time), show_alert=True)
    except Exception:
       return await msg.answer("Status is temporarily unavailable.", show_alert=True)
      
@Client.on_callback_query(filters.regex(r'^close_btn$'))
async def close(bot, update):
    await update.answer()
    await update.message.delete()
