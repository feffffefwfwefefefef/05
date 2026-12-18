"""
mediainfo.py - turns ffprobe JSON into caption fields.

Everything here works ONLY from the video's own metadata (tracks, tags, codec
info). Nothing depends on the file name, so a file called "video123.mkv" still
gets its quality, audio languages and subtitle languages.
"""
import re
import html as _html

CAPTION_LIMIT = 1024

# --------------------------------------------------------------------------- #
# Languages                                                                    #
# --------------------------------------------------------------------------- #
# (display name, every ISO 639-1 / 639-2 code we should accept)
_LANG_TABLE = [
    ("Tamil", "ta", "tam"), ("Telugu", "te", "tel"), ("Malayalam", "ml", "mal"),
    ("Kannada", "kn", "kan"), ("Hindi", "hi", "hin"), ("English", "en", "eng"),
    ("Bengali", "bn", "ben"), ("Marathi", "mr", "mar"), ("Punjabi", "pa", "pan"),
    ("Gujarati", "gu", "guj"), ("Odia", "or", "ori", "ory"), ("Assamese", "as", "asm"),
    ("Urdu", "ur", "urd"), ("Nepali", "ne", "nep"), ("Sinhala", "si", "sin"),
    ("Bhojpuri", "bho"), ("Korean", "ko", "kor"), ("Japanese", "ja", "jpn", "jap"),
    ("Chinese", "zh", "zho", "chi", "cmn", "yue"), ("Arabic", "ar", "ara"),
    ("Spanish", "es", "spa"), ("French", "fr", "fra", "fre"), ("German", "de", "deu", "ger"),
    ("Italian", "it", "ita"), ("Portuguese", "pt", "por"), ("Russian", "ru", "rus"),
    ("Turkish", "tr", "tur"), ("Thai", "th", "tha"), ("Indonesian", "id", "ind"),
    ("Vietnamese", "vi", "vie"), ("Malay", "ms", "msa", "may"),
    ("Filipino", "fil", "tl", "tgl"), ("Dutch", "nl", "nld", "dut"),
    ("Polish", "pl", "pol"), ("Swedish", "sv", "swe"), ("Danish", "da", "dan"),
    ("Norwegian", "no", "nor", "nb", "nob", "nn"), ("Finnish", "fi", "fin"),
    ("Hebrew", "he", "heb", "iw"), ("Greek", "el", "ell", "gre"),
    ("Czech", "cs", "ces", "cze"), ("Hungarian", "hu", "hun"),
    ("Romanian", "ro", "ron", "rum"), ("Ukrainian", "uk", "ukr"),
    ("Croatian", "hr", "hrv"), ("Bulgarian", "bg", "bul"), ("Serbian", "sr", "srp"),
    ("Slovak", "sk", "slk", "slo"), ("Slovenian", "sl", "slv"), ("Persian", "fa", "fas", "per"),
    ("Icelandic", "is", "isl", "ice"), ("Catalan", "ca", "cat"), ("Burmese", "my", "mya", "bur"),
    ("Khmer", "km", "khm"), ("Swahili", "sw", "swa"), ("Afrikaans", "af", "afr"),
    ("Latin", "la", "lat"), ("Lithuanian", "lt", "lit"), ("Latvian", "lv", "lav"),
    ("Estonian", "et", "est"), ("Mongolian", "mn", "mon"), ("Tibetan", "bo", "bod", "tib"),
]
_CODE_TO_NAME = {}
_NAME_TO_NAME = {}
for _row in _LANG_TABLE:
    _NAME_TO_NAME[_row[0].lower()] = _row[0]
    for _c in _row[1:]:
        _CODE_TO_NAME[_c] = _row[0]
_NAME_TO_NAME.update({"tamil": "Tamil", "telugu": "Telugu", "oriya": "Odia", "mandarin": "Chinese",
                      "cantonese": "Chinese", "tagalog": "Filipino"})

# 3-letter words that are real language codes but also ordinary words/names -
# never trust them when they merely appear inside a track title.
_AMBIGUOUS_TOKENS = {"sin", "pan", "mar", "may", "per", "ice", "bur", "ben", "dan", "nor",
                     "fin", "ell", "ger", "fre", "gre", "jap", "tag", "est", "lat", "mon",
                     "bod", "tib", "slo", "ori", "ory", "bho", "lit", "lav", "dut"}


def _norm_code(value):
    value = str(value or "").strip().lower()
    if not value or value in ("und", "unk", "unknown", "zxx", "mis", "mul"):
        return ""
    return re.split(r"[-_]", value)[0]


def _name_from_text(text):
    """Find a language in free text such as a track title ("Tamil - DDP 5.1")."""
    for token in re.findall(r"[A-Za-z]+", str(text or "")):
        t = token.lower()
        if t in _NAME_TO_NAME:
            return _NAME_TO_NAME[t]
        if len(t) == 3 and t in _CODE_TO_NAME and t not in _AMBIGUOUS_TOKENS:
            return _CODE_TO_NAME[t]
    return ""


def lang_name(tags_or_code, tags=None):
    """
    Language of a stream from its tags, trying in order:
    language_ietf -> language -> title -> handler_name -> content-detected.
    Tag names are matched case-insensitively (mkv uses LANGUAGE, mp4 uses language).

    Muxers very often leave the tag at the default "eng" while the track title says
    e.g. "Hindi DD5.1" - in that case the title is the truth, so it wins.
    """
    if isinstance(tags_or_code, dict):
        raw = tags_or_code
    else:
        raw = dict(tags or {})
        if tags_or_code:
            raw.setdefault("language", tags_or_code)
    t = {str(k).lower(): v for k, v in raw.items()}

    tag_lang = ""
    for key in ("language_ietf", "language"):
        code = _norm_code(t.get(key))
        if code in _CODE_TO_NAME:
            tag_lang = _CODE_TO_NAME[code]
            break
        if code in _NAME_TO_NAME:
            tag_lang = _NAME_TO_NAME[code]
            break
    title_lang = ""
    for key in ("title", "handler_name", "name"):
        title_lang = _name_from_text(t.get(key))
        if title_lang:
            break
    if tag_lang and title_lang and title_lang != tag_lang and tag_lang == "English":
        return title_lang                      # "eng" tag is usually just the default
    if tag_lang:
        return tag_lang
    if title_lang:
        return title_lang
    return str(t.get("language_detected") or "")


# --------------------------------------------------------------------------- #
# Language of subtitle TEXT (used when a subtitle track has no usable tag)     #
# --------------------------------------------------------------------------- #
_SCRIPTS = [
    ("Tamil", [(0x0B80, 0x0BFF)]), ("Telugu", [(0x0C00, 0x0C7F)]), ("Kannada", [(0x0C80, 0x0CFF)]),
    ("Malayalam", [(0x0D00, 0x0D7F)]), ("Hindi", [(0x0900, 0x097F)]), ("Bengali", [(0x0980, 0x09FF)]),
    ("Punjabi", [(0x0A00, 0x0A7F)]), ("Gujarati", [(0x0A80, 0x0AFF)]), ("Odia", [(0x0B00, 0x0B7F)]),
    ("Sinhala", [(0x0D80, 0x0DFF)]), ("Thai", [(0x0E00, 0x0E7F)]),
    ("Korean", [(0xAC00, 0xD7AF), (0x1100, 0x11FF), (0x3130, 0x318F)]),
    ("Japanese", [(0x3040, 0x30FF)]), ("Chinese", [(0x4E00, 0x9FFF)]), ("Arabic", [(0x0600, 0x06FF)]),
    ("Russian", [(0x0400, 0x04FF)]), ("Hebrew", [(0x0590, 0x05FF)]), ("Greek", [(0x0370, 0x03FF)]),
]
_STOPWORDS = {
    "English": "the and you that with have this what for not are was but your from they will would there just it's i'm don't".split(),
    "Spanish": "que los las por para una con está pero como esto qué usted tú yo muy más".split(),
    "French": "les des est une pas que vous nous je il elle dans pour avec c'est suis très".split(),
    "German": "der die das und ist nicht ich du ein eine mit zu den von sie auch".split(),
    "Portuguese": "não você uma com para que os as está mais mas isso são ele".split(),
    "Italian": "che non per una sono con ma questo della molto anche sei".split(),
    "Indonesian": "yang dan tidak itu ini aku kamu dengan untuk apa saya dia".split(),
    "Turkish": "bir bu ve için değil ben sen çok ama ne mi".split(),
    "Dutch": "het een niet ik je dat van zijn maar met ook".split(),
}
_ASS_TAGS = re.compile(r"\{[^}]*\}")


def _in_ranges(cp, ranges):
    return any(lo <= cp <= hi for lo, hi in ranges)


def detect_text_language(text, tagged=False):
    """
    Guess the language of subtitle text. Non-Latin scripts are identified by their
    Unicode block (very reliable); Latin text is matched against common words.
    `tagged=True` means the track already has a language tag, so only a strong,
    clear non-Latin result is returned (to correct a wrong tag).
    Returns "" when unsure.
    """
    text = _ASS_TAGS.sub(" ", str(text or ""))
    letters = [c for c in text if c.isalpha()]
    if len(letters) < 12:
        return ""
    counts = {}
    for c in letters:
        cp = ord(c)
        for name, ranges in _SCRIPTS:
            if _in_ranges(cp, ranges):
                counts[name] = counts.get(name, 0) + 1
                break
    non_latin = sum(counts.values())
    if non_latin:
        best = max(counts, key=counts.get)
        if counts.get("Japanese", 0) >= 3:
            best = "Japanese"                          # kana present -> not Chinese
        share = non_latin / len(letters)
        if non_latin >= 8 and share >= (0.5 if tagged else 0.2):
            return best
    if tagged:
        return ""
    words = re.findall(r"[^\W\d_]+(?:'[^\W\d_]+)?", text.lower())
    if len(words) < 12:
        return ""
    scores = {lang: sum(1 for w in words if w in set(sw)) for lang, sw in _STOPWORDS.items()}
    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    top, second = ranked[0], ranked[1]
    if top[1] >= 5 and top[1] >= 1.5 * max(second[1], 1) and top[1] / len(words) >= 0.08:
        return top[0]
    return ""


# --------------------------------------------------------------------------- #
# Codecs / layout helpers                                                      #
# --------------------------------------------------------------------------- #
_AUDIO_CODEC = {"aac": "AAC", "ac3": "DD", "eac3": "DDP", "dts": "DTS", "truehd": "TrueHD",
                "mp3": "MP3", "mp2": "MP2", "opus": "Opus", "flac": "FLAC", "vorbis": "Vorbis",
                "alac": "ALAC", "wmav2": "WMA", "amr_nb": "AMR"}
_VIDEO_CODEC = {"h264": "H.264", "hevc": "HEVC", "av1": "AV1", "vp9": "VP9", "vp8": "VP8",
                "mpeg4": "MPEG-4", "mpeg2video": "MPEG-2", "vc1": "VC-1", "msmpeg4v3": "MPEG-4"}
_SUB_CODEC = {"subrip": "SRT", "srt": "SRT", "ass": "ASS", "ssa": "SSA", "mov_text": "TX3G",
              "webvtt": "VTT", "hdmv_pgs_subtitle": "PGS", "dvd_subtitle": "VobSub",
              "dvb_subtitle": "DVB", "text": "TXT"}
_CHANNELS = {1: "1.0", 2: "2.0", 3: "2.1", 4: "4.0", 5: "5.0", 6: "5.1", 7: "6.1", 8: "7.1"}


def _channels(stream):
    layout = str(stream.get("channel_layout") or "")
    m = re.match(r"(\d)\.(\d)", layout)
    if m:
        return f"{m.group(1)}.{m.group(2)}"
    return _CHANNELS.get(int(stream.get("channels") or 0), "")


def _audio_codec_name(stream):
    codec = str(stream.get("codec_name") or "").lower()
    profile = str(stream.get("profile") or "")
    if codec == "dts":
        if "MA" in profile:
            return "DTS-HD MA"
        if "HRA" in profile or "High Resolution" in profile:
            return "DTS-HD HRA"
        if "X" in profile.split():
            return "DTS:X"
    name = _AUDIO_CODEC.get(codec, codec.upper())
    if "atmos" in profile.lower() and codec in ("eac3", "truehd"):
        name += " Atmos"
    return name


_W_CLASSES = [(3600, 2160), (2400, 1440), (1800, 1080), (1200, 720), (1000, 576),
              (900, 540), (700, 480), (560, 360), (400, 240)]
_H_CLASSES = [(2000, 2160), (1300, 1440), (1000, 1080), (680, 720), (560, 576),
              (500, 540), (460, 480), (340, 360), (220, 240)]


def quality_label(width, height):
    """
    Resolution class from the real picture size (never from the file name).
    Width and height are both considered and the higher class wins, so cropped
    widescreen (1920x800 -> 1080p, 1280x536 -> 720p, 720x404 -> 480p) and 4:3
    (1440x1080 -> 1080p) are right. Portrait video is rotated first.
    """
    w, h = int(width or 0), int(height or 0)
    if not (w and h):
        return ""
    if h > w:
        w, h = h, w
    cw = next((c for lo, c in _W_CLASSES if w >= lo), 0)
    ch = next((c for lo, c in _H_CLASSES if h >= lo), 0)
    best = max(cw, ch)
    return f"{best}p" if best else f"{h}p"


def _fps(stream):
    try:
        num, den = str(stream.get("avg_frame_rate") or "0/1").split("/")
        value = float(num) / float(den)
    except (ValueError, ZeroDivisionError):
        return ""
    if value < 5 or value > 130:
        return ""
    text = f"{value:.3f}".rstrip("0").rstrip(".")
    return text


def _hdr(stream):
    for side in stream.get("side_data_list") or []:
        if "dovi" in str(side.get("side_data_type") or "").lower():
            return "Dolby Vision"
    transfer = str(stream.get("color_transfer") or "").lower()
    if transfer == "smpte2084":
        return "HDR10"
    if transfer == "arib-std-b67":
        return "HLG"
    return ""


def _bit_depth(stream):
    bits = str(stream.get("bits_per_raw_sample") or "")
    if bits.isdigit() and int(bits) > 8:
        return f"{int(bits)}bit"
    m = re.search(r"p(10|12)(?:le|be)?$", str(stream.get("pix_fmt") or ""))
    return f"{m.group(1)}bit" if m else ""


def _parse_hms(value):
    m = re.match(r"^(\d+):(\d{2}):(\d{2}(?:\.\d+)?)$", str(value or "").strip())
    if not m:
        return None
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))


def _join_limit(items, limit=14):
    items = list(items)
    if len(items) > limit:
        return ", ".join(items[:limit]) + f" +{len(items) - limit} more"
    return ", ".join(items)


def _number_duplicates(names):
    """['English','English','Tamil'] -> ['English (1)','English (2)','Tamil']"""
    totals = {}
    for n in names:
        totals[n] = totals.get(n, 0) + 1
    seen, out = {}, []
    for n in names:
        if totals[n] > 1:
            seen[n] = seen.get(n, 0) + 1
            out.append(f"{n} ({seen[n]})")
        else:
            out.append(n)
    return out


def _unique(seq):
    out = []
    for x in seq:
        if x and x not in out:
            out.append(x)
    return out


# --------------------------------------------------------------------------- #
# ffprobe JSON  ->  caption fields                                             #
# --------------------------------------------------------------------------- #
def summarize(info, mode="full"):
    """
    mode: "head"       - only the start of the file was read
          "head+tail"  - start and end were read
          "full"       - whole file
    Returns a dict of caption fields (empty dict when no tracks were found).
    """
    streams = info.get("streams") or []
    if not streams:
        return {}
    fmt = info.get("format") or {}
    videos = [s for s in streams if s.get("codec_type") == "video"
              and not (s.get("disposition") or {}).get("attached_pic")]
    audios = [s for s in streams if s.get("codec_type") == "audio"]
    subs = [s for s in streams if s.get("codec_type") == "subtitle"]
    video = max(videos, key=lambda v: int(v.get("width") or 0) * int(v.get("height") or 0)) if videos else {}
    width, height = int(video.get("width") or 0), int(video.get("height") or 0)

    # ---- audio: each language once, all languages; "" when there is none ---- #
    audio_names, audio_labels = [], []
    for a in audios:
        tags = a.get("tags") or {}
        name = lang_name(tags)
        audio_names.append(name)
        tech = [x for x in (_audio_codec_name(a), _channels(a)) if x]
        extra = [" ".join(tech)] if tech else []
        if (a.get("disposition") or {}).get("comment") or "commentary" in str(tags.get("title", "")).lower():
            extra.append("Commentary")
        if name:
            audio_labels.append(name + (f" ({', '.join(extra)})" if extra else ""))
    audio = _join_limit(_unique(audio_names), 80)

    # ---- subtitles: each language once, all languages; "" when none ---------- #
    sub_names, sub_labels = [], []
    for sb in subs:
        tags = sb.get("tags") or {}
        name = lang_name(tags)
        sub_names.append(name)
        disp = sb.get("disposition") or {}
        title = str(tags.get("title", "")).lower()
        extra = [_SUB_CODEC.get(str(sb.get("codec_name") or "").lower(), "")]
        if disp.get("forced") or "forced" in title:
            extra.append("Forced")
        if disp.get("hearing_impaired") or "sdh" in title:
            extra.append("SDH")
        extra = [x for x in extra if x]
        if name:
            sub_labels.append(name + (f" ({', '.join(extra)})" if extra else ""))
    subtitles = _join_limit(_unique(sub_names), 80)

    # ---- video ---------------------------------------------------------- #
    vcodec = _VIDEO_CODEC.get(str(video.get("codec_name") or "").lower(),
                              str(video.get("codec_name") or "").upper())
    fps = _fps(video)
    hdr = _hdr(video)
    depth = _bit_depth(video)
    video_info = " • ".join(x for x in (vcodec, depth, hdr, f"{fps}fps" if fps else "") if x)

    # ---- duration (only when the amount we read makes it trustworthy) ---- #
    duration = None
    try:
        fmt_duration = float(fmt.get("duration") or 0)
    except (TypeError, ValueError):
        fmt_duration = 0
    if fmt_duration > 0:
        if mode in ("head+tail", "full") or info.get("_explicit_duration"):
            duration = fmt_duration
        else:  # head only: trust it only if the muxer wrote an explicit DURATION tag
            for holder in [fmt] + streams:
                for k, v in (holder.get("tags") or {}).items():
                    if str(k).lower() == "duration" and _parse_hms(v):
                        duration = _parse_hms(v)
                        break
                if duration:
                    break

    meta_title = str((fmt.get("tags") or {}).get("title") or
                     next((v for k, v in (fmt.get("tags") or {}).items() if str(k).lower() == "title"), "")).strip()

    return {
        "quality": quality_label(width, height),
        "resolution": f"{width}x{height}" if width and height else "",
        "audio": audio,
        "subtitles": subtitles,
        "audio_detail": _join_limit(audio_labels, 80),
        "subtitle_detail": _join_limit(sub_labels, 80),
        "audio_count": str(len(audios)),
        "sub_count": str(len(subs)),
        "video_codec": vcodec,
        "audio_codec": _audio_codec_name(audios[0]) if audios else "",
        "video_info": video_info,
        "fps": fps,
        "hdr": hdr,
        "bit_depth": depth,
        "probe_duration": duration,
        "meta_title": meta_title,
    }


# --------------------------------------------------------------------------- #
# Default (no template) caption                                                #
# --------------------------------------------------------------------------- #
_GENERIC_TITLE = re.compile(r"(?i)^(video|vid|file|movie|clip|film|untitled|download|new|img|dsc|mov|pxl|screen\w*|rec\w*)?[\W_\d]*[a-f0-9]*$")


def pick_title(clean_title, meta_title):
    """Use the container's own title tag when the file name carries no real title."""
    letters = len(re.sub(r"[^A-Za-z]", "", clean_title or ""))
    if (letters < 3 or _GENERIC_TITLE.match(clean_title or "")) and meta_title and len(meta_title) > 2:
        return meta_title
    return clean_title or meta_title or ""


_LABEL_LINE = re.compile(
    r"^\W*(?:file\s*name|name|size|file\s*size|quality|resolution|audios?|languages?|"
    r"subs?|subtitles?|duration|format|codec|video|source)\b\s*[:：]", re.I)
_TAGS = re.compile(r"<[^>]+>")


def _leftover_original(original_html, filename):
    """Lines of the original caption that are NOT metadata we regenerate."""
    keep = []
    for line in (original_html or "").split("\n"):
        plain = _html.unescape(_TAGS.sub("", line)).strip()
        if not plain:
            if keep and keep[-1] != "":
                keep.append("")
            continue
        if _LABEL_LINE.match(plain):
            continue
        if plain.lower() == (filename or "").lower() or re.search(
                r"\.(mkv|mp4|avi|mov|m4v|webm|mp3|m4a|flac|zip|rar|7z)\s*$", plain, re.I):
            continue
        keep.append(line)
    while keep and keep[-1] == "":
        keep.pop()
    return "\n".join(keep).strip()


def esc(text):
    return _html.escape(str(text or ""), quote=False)


def build_default_caption(f, original_html="", limit=CAPTION_LIMIT):
    """
    The automatic caption (plain, simple):

        🎬 Full Title
        📁 file name.mkv

        💾 Size: 26.19 MB
        ⏱ Duration: 1:00
        🎞 Quality: 1080p
        🔊 Audio: Tamil, English, Telugu
        💬 Subtitles: English, Hindi

    Always fits in `limit`; leftover text of the original caption (e.g. a channel
    link) is appended only when there is room.
    """
    title = esc(f.get("display_title") or f.get("name") or f.get("filename"))
    filename = esc(f.get("filename"))
    lines = [f"🎬 {title}"]
    if filename and filename != title:
        lines.append(f"📁 {filename}")
    lines.append("")
    if f.get("size"):
        lines.append(f"💾 Size: {f['size']}")
    if f.get("duration"):
        lines.append(f"⏱ Duration: {f['duration']}")
    for icon, label, key in (("🎞", "Quality", "quality"), ("🔊", "Audio", "audio"), ("💬", "Subtitles", "subtitles")):
        lines.append(f"{icon} {label}: {esc(f.get(key))}".rstrip() if f.get(key) else f"{icon} {label}:")
    text = "\n".join(lines)

    if len(text) > limit:  # absurdly long title: shorten the title/file lines only
        keep = lines[3:] if filename and filename != title else lines[2:]
        text = "\n".join([f"🎬 {title[:150]}"] + [""] + keep)[:limit]

    extra = _leftover_original(original_html, f.get("filename"))
    if extra and len(text) + 2 + len(extra) <= limit:
        text += "\n\n" + extra
    return text
