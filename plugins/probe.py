# /probe - send a video/file to the bot (or reply to one with /probe) to see exactly
# what the caption builder can read from it, and why something may be missing.
import shutil
from pyrogram import Client, filters
from .regix import probe_details, custom_caption
from mediainfo import lang_name


def _track_line(i, st):
    tags = st.get("tags") or {}
    lang_tag = tags.get("language", "-")
    title = tags.get("title", "")
    name = lang_name(tags) or "UNKNOWN"
    extra = f" | {st.get('width')}x{st.get('height')}" if st.get("codec_type") == "video" else ""
    return (f"{i}. {st.get('codec_type')} {st.get('codec_name')} | lang tag: {lang_tag} "
            f"→ {name}" + (f" | title: {title}" if title else "") + extra)


async def _run(client, message, target):
    if not (target and (target.video or target.document)):
        return await message.reply_text("Reply to a video/document with /probe (or send the file with caption /probe).")
    status = await message.reply_text("Reading the file's metadata...")
    ffprobe = shutil.which("ffprobe")
    summary, streams, notes = await probe_details(client, target)
    lines = [f"ffprobe on server: {'OK' if ffprobe else 'MISSING - install ffmpeg!'}"]
    lines += ["• " + n for n in notes]
    if streams:
        lines.append("")
        lines += [_track_line(i, st) for i, st in enumerate(streams)]
    else:
        lines.append("\nNo tracks could be read.")
    result = await custom_caption(client, target, None)
    lines.append("\nCaption the bot will use:\n" + (result or "(none)"))
    await status.edit_text("\n".join(lines)[:4000], parse_mode=None)


@Client.on_message(filters.private & filters.command("probe"))
async def probe_cmd(client, message):
    # works as a reply to a file, or on a file sent with the caption /probe
    await _run(client, message, message.reply_to_message or message)
