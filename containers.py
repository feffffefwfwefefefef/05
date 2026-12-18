"""
containers.py - reads track info straight from MKV / MP4 headers (pure Python).

Used when ffprobe is missing or cannot read a partially downloaded file
(e.g. anime MKVs whose font attachments are larger than the part we fetched).
Returns the same JSON shape as `ffprobe -show_streams -show_format`, so
mediainfo.summarize() works on it unchanged.
"""
import os
import struct

# --------------------------------------------------------------------------- #
# Matroska / WebM                                                              #
# --------------------------------------------------------------------------- #
_MKV_CODEC = {
    "V_MPEG4/ISO/AVC": "h264", "V_MPEGH/ISO/HEVC": "hevc", "V_AV1": "av1", "V_VP9": "vp9",
    "V_VP8": "vp8", "V_MPEG2": "mpeg2video", "V_MS/VFW/FOURCC": "mpeg4", "V_MPEG4/ISO/ASP": "mpeg4",
    "A_AAC": "aac", "A_AC3": "ac3", "A_EAC3": "eac3", "A_DTS": "dts", "A_TRUEHD": "truehd",
    "A_OPUS": "opus", "A_FLAC": "flac", "A_VORBIS": "vorbis", "A_MPEG/L3": "mp3",
    "A_MPEG/L2": "mp2", "A_ALAC": "alac", "A_PCM/INT/LIT": "pcm_s16le",
    "S_TEXT/UTF8": "subrip", "S_TEXT/ASCII": "subrip", "S_TEXT/ASS": "ass", "S_TEXT/SSA": "ssa",
    "S_ASS": "ass", "S_SSA": "ssa", "S_HDMV/PGS": "hdmv_pgs_subtitle", "S_VOBSUB": "dvd_subtitle",
    "S_TEXT/WEBVTT": "webvtt", "S_DVBSUB": "dvb_subtitle",
}
_MAX_ELEMENT = 16 * 1024 * 1024   # never load more than this for a header element


def _vint(data, pos, keep_marker):
    """Read an EBML variable-length integer from bytes. Returns (value, length) or (None, 0)."""
    if pos >= len(data):
        return None, 0
    first = data[pos]
    length, mask = 1, 0x80
    while length <= 8 and not (first & mask):
        mask >>= 1
        length += 1
    if length > 8 or pos + length > len(data):
        return None, 0
    value = first if keep_marker else first & (mask - 1)
    for b in data[pos + 1: pos + length]:
        value = (value << 8) | b
    if not keep_marker and value == (1 << (7 * length)) - 1:
        value = -1                      # "unknown size"
    return value, length


def _iter(data):
    pos, n = 0, len(data)
    while pos < n:
        eid, l1 = _vint(data, pos, True)
        if eid is None:
            return
        size, l2 = _vint(data, pos + l1, False)
        if size is None:
            return
        start = pos + l1 + l2
        if size < 0:
            size = n - start
        yield eid, data[start:start + size]
        pos = start + size


def _uint(d):
    return int.from_bytes(d, "big") if d else 0


def _str(d):
    return d.split(b"\0", 1)[0].decode("utf-8", "replace").strip()


def _float(d):
    if len(d) == 4:
        return struct.unpack(">f", d)[0]
    if len(d) == 8:
        return struct.unpack(">d", d)[0]
    return 0.0


def _mkv_track(data):
    t = {"num": 0, "type": 0, "codec": "", "lang": "und", "bcp47": "", "name": "", "forced": 0, "default": 0,
         "hi": 0, "comment": 0, "w": 0, "h": 0, "ch": 0, "dur": 0, "transfer": 0, "bits": 0}
    for eid, d in _iter(data):
        if eid == 0xD7: t["num"] = _uint(d)
        elif eid == 0x83: t["type"] = _uint(d)
        elif eid == 0x86: t["codec"] = _str(d)
        elif eid == 0x22B59C: t["lang"] = _str(d) or "und"
        elif eid == 0x22B59D: t["bcp47"] = _str(d)
        elif eid == 0x536E: t["name"] = _str(d)
        elif eid == 0x55AA: t["forced"] = _uint(d)
        elif eid == 0x88: t["default"] = _uint(d)
        elif eid == 0x55AB: t["hi"] = _uint(d)
        elif eid == 0x55AF: t["comment"] = _uint(d)
        elif eid == 0x23E383: t["dur"] = _uint(d)
        elif eid == 0xE0:                                   # Video
            for e2, d2 in _iter(d):
                if e2 == 0xB0: t["w"] = _uint(d2)
                elif e2 == 0xBA: t["h"] = _uint(d2)
                elif e2 == 0x55B0:                          # Colour
                    for e3, d3 in _iter(d2):
                        if e3 == 0x55BA: t["transfer"] = _uint(d3)
                        elif e3 == 0x55B2: t["bits"] = _uint(d3)
        elif eid == 0xE1:                                   # Audio
            for e2, d2 in _iter(d):
                if e2 == 0x9F: t["ch"] = _uint(d2)
    return t


def parse_mkv(path):
    """Returns ffprobe-style dict, or None if the file isn't (readably) Matroska."""
    try:
        with open(path, "rb") as f:
            if f.read(4) != b"\x1a\x45\xdf\xa3":
                return None

            def header():
                raw = f.read(16)
                eid, l1 = _vint(raw, 0, True)
                if eid is None:
                    return None
                size, l2 = _vint(raw, l1, False)
                if size is None:
                    return None
                f.seek(f.tell() - len(raw) + l1 + l2)
                return eid, size

            f.seek(0)
            h = header()                               # EBML header: skip
            if not h:
                return None
            f.seek(f.tell() + h[1])
            h = header()                               # Segment
            if not h or h[0] != 0x18538067:
                return None

            tracks, scale, duration, title = [], 1000000, 0.0, ""
            have_tracks = have_info = False
            while not (have_tracks and have_info):
                h = header()
                if not h:
                    break
                eid, size = h
                if eid == 0x1F43B675:                   # first Cluster: header is over
                    break
                if eid in (0x1549A966, 0x1654AE6B) and 0 <= size <= _MAX_ELEMENT:
                    data = f.read(size)
                    if len(data) < size:
                        break                           # truncated inside the element
                    if eid == 0x1654AE6B:
                        have_tracks = True
                        for e2, d2 in _iter(data):
                            if e2 == 0xAE:
                                tracks.append(_mkv_track(d2))
                    else:
                        have_info = True
                        raw_dur = 0.0
                        for e2, d2 in _iter(data):
                            if e2 == 0x2AD7B1: scale = _uint(d2) or scale
                            elif e2 == 0x4489: raw_dur = _float(d2)
                            elif e2 == 0x7BA9: title = _str(d2)
                        duration = raw_dur * scale / 1e9
                else:
                    if size < 0:
                        break
                    f.seek(f.tell() + size)             # skip (attachments, seekhead, ...)
            if not tracks:
                return None
    except Exception:
        return None

    streams = []
    for i, t in enumerate(tracks):
        kind = {1: "video", 2: "audio", 17: "subtitle"}.get(t["type"])
        if not kind:
            continue
        tags = {"language": t["lang"]} if t["lang"] != "und" else {}
        if t["bcp47"]:
            tags["language_ietf"] = t["bcp47"]
        if t["name"]:
            tags["title"] = t["name"]
        codec = _MKV_CODEC.get(t["codec"], t["codec"].split("/")[-1].lower())
        s = {"index": i, "codec_type": kind, "codec_name": codec, "tags": tags,
             "disposition": {"forced": t["forced"], "default": t["default"],
                             "hearing_impaired": t["hi"], "comment": t["comment"]}}
        if kind == "video":
            s.update(width=t["w"], height=t["h"])
            if t["dur"]:
                s["avg_frame_rate"] = f"1000000000/{t['dur']}"
            if t["transfer"] == 16: s["color_transfer"] = "smpte2084"
            elif t["transfer"] == 18: s["color_transfer"] = "arib-std-b67"
            if t["bits"] > 8: s["bits_per_raw_sample"] = str(t["bits"])
        elif kind == "audio":
            s["channels"] = t["ch"]
        streams.append(s)
    fmt = {"format_name": "matroska,webm", "tags": {"title": title} if title else {}}
    if duration > 0:
        fmt["duration"] = str(duration)
    return {"streams": streams, "format": fmt, "_explicit_duration": duration > 0}


def mkv_subtitle_samples(path, max_chars=6000, max_clusters=400):
    """
    Collect real subtitle text for every text-subtitle track in an MKV, by reading
    the Blocks of the first clusters that are present in the (possibly partial) file.
    Returns {ordinal_of_subtitle_track: text}. Image subtitles (PGS/VobSub) give no text.
    """
    out = {}
    try:
        size_total = os.path.getsize(path)
        with open(path, "rb") as f:
            if f.read(4) != b"\x1a\x45\xdf\xa3":
                return {}

            def header():
                pos = f.tell()
                raw = f.read(16)
                eid, l1 = _vint(raw, 0, True)
                if eid is None:
                    return None
                size, l2 = _vint(raw, l1, False)
                if size is None:
                    return None
                f.seek(pos + l1 + l2)
                return eid, size

            f.seek(0)
            h = header()
            f.seek(f.tell() + h[1])
            h = header()
            if not h or h[0] != 0x18538067:
                return {}
            wanted = {}                       # track number -> (ordinal, codec)
            clusters = 0
            while clusters < max_clusters:
                h = header()
                if not h:
                    break
                eid, size = h
                start = f.tell()
                if eid == 0x1654AE6B and 0 <= size <= _MAX_ELEMENT:
                    data = f.read(size)
                    ordinal = 0
                    for e2, d2 in _iter(data):
                        if e2 == 0xAE:
                            t = _mkv_track(d2)
                            if t["type"] == 17:
                                wanted[t["num"]] = (ordinal, _MKV_CODEC.get(t["codec"], t["codec"]))
                                ordinal += 1
                    continue
                if eid == 0x1F43B675:
                    clusters += 1
                    if not wanted:
                        break
                    avail = size_total - start
                    n = avail if size < 0 else min(size, avail)
                    cdata = f.read(min(n, 8 * 1024 * 1024))
                    for e2, d2 in _iter(cdata):
                        block = None
                        if e2 == 0xA3:
                            block = d2
                        elif e2 == 0xA0:
                            for e3, d3 in _iter(d2):
                                if e3 == 0xA1:
                                    block = d3
                        if not block:
                            continue
                        tn, l = _vint(block, 0, False)
                        if tn not in wanted:
                            continue
                        ordinal, codec = wanted[tn]
                        payload = block[l + 3:]
                        if not payload or codec in ("hdmv_pgs_subtitle", "dvd_subtitle"):
                            continue
                        text = payload.decode("utf-8", "replace")
                        if codec in ("ass", "ssa", "S_TEXT/ASS", "S_TEXT/SSA"):
                            parts = text.split(",", 8)           # ReadOrder,Layer,Style,Name,ML,MR,MV,Effect,Text
                            text = parts[8] if len(parts) > 8 else ""
                            text = text.replace("\\N", " ").replace("\\n", " ").replace("\\h", " ")
                        if len(out.get(ordinal, "")) < max_chars:
                            out[ordinal] = out.get(ordinal, "") + "\n" + text
                    if all(len(out.get(o, "")) >= max_chars for o, _c in wanted.values()):
                        break
                    if size < 0 or start + size >= size_total:
                        break
                    f.seek(start + size)
                    continue
                if size < 0:
                    break
                f.seek(start + size)
    except Exception:
        return out
    return out


# --------------------------------------------------------------------------- #
# MP4 / MOV                                                                    #
# --------------------------------------------------------------------------- #
_MP4_CODEC = {"avc1": "h264", "avc3": "h264", "hvc1": "hevc", "hev1": "hevc", "av01": "av1",
              "vp09": "vp9", "mp4v": "mpeg4", "mp4a": "aac", "ac-3": "ac3", "ec-3": "eac3",
              "Opus": "opus", "fLaC": "flac", "alac": "alac", "tx3g": "mov_text", "wvtt": "webvtt"}


def _boxes(data, pos=0, end=None):
    end = len(data) if end is None else end
    while pos + 8 <= end:
        size, typ = struct.unpack(">I4s", data[pos:pos + 8])
        hl = 8
        if size == 1 and pos + 16 <= end:
            size = struct.unpack(">Q", data[pos + 8:pos + 16])[0]
            hl = 16
        elif size == 0:
            size = end - pos
        if size < hl:
            return
        yield typ.decode("latin-1"), data[pos + hl:min(pos + size, end)]
        pos += size


def _find(data, *path):
    for name in path:
        for typ, body in _boxes(data):
            if typ == name:
                data = body
                break
        else:
            return None
    return data


def _mp4_track(trak):
    out = {"w": 0, "h": 0, "lang": "und", "kind": "", "codec": "", "ch": 0, "name": ""}
    tkhd = _find(trak, "tkhd")
    if tkhd:
        off = 88 if tkhd[0] == 1 else 76
        if len(tkhd) >= off + 8:
            out["w"] = struct.unpack(">I", tkhd[off:off + 4])[0] >> 16
            out["h"] = struct.unpack(">I", tkhd[off + 4:off + 8])[0] >> 16
    mdhd = _find(trak, "mdia", "mdhd")
    if mdhd:
        off = 32 if mdhd[0] == 1 else 20
        if len(mdhd) >= off + 2:
            code = struct.unpack(">H", mdhd[off:off + 2])[0]
            if code:
                out["lang"] = "".join(chr(((code >> s) & 31) + 0x60) for s in (10, 5, 0))
    hdlr = _find(trak, "mdia", "hdlr")
    if hdlr and len(hdlr) >= 12:
        kind = hdlr[8:12].decode("latin-1")
        out["kind"] = {"vide": "video", "soun": "audio", "subt": "subtitle",
                       "sbtl": "subtitle", "text": "subtitle", "clcp": "subtitle"}.get(kind, "")
        out["name"] = _str(hdlr[24:]) if len(hdlr) > 24 else ""
    stsd = _find(trak, "mdia", "minf", "stbl", "stsd")
    if stsd and len(stsd) >= 16:
        entry = stsd[8:]
        fourcc = entry[4:8].decode("latin-1")
        out["codec"] = _MP4_CODEC.get(fourcc, fourcc.strip().lower())
        if out["kind"] == "audio" and len(entry) >= 26:
            out["ch"] = struct.unpack(">H", entry[24:26])[0]
    return out


def parse_mp4(path):
    try:
        size_total = os.path.getsize(path)
        with open(path, "rb") as f:
            if f.read(12)[4:8] not in (b"ftyp", b"moov", b"free", b"mdat", b"wide", b"skip"):
                return None
            pos, moov = 0, None
            while pos + 8 <= size_total:
                f.seek(pos)
                hdr = f.read(16)
                size, typ = struct.unpack(">I4s", hdr[:8])
                hl = 8
                if size == 1:
                    size = struct.unpack(">Q", hdr[8:16])[0]
                    hl = 16
                elif size == 0:
                    size = size_total - pos
                if size < hl:
                    break
                if typ == b"moov":
                    if pos + size > size_total or size > _MAX_ELEMENT * 2:
                        return None                     # moov is cut off
                    f.seek(pos + hl)
                    moov = f.read(size - hl)
                    break
                pos += size
            if not moov:
                return None
    except Exception:
        return None

    streams, duration = [], 0.0
    mvhd = _find(moov, "mvhd")
    if mvhd and len(mvhd) >= 20:
        if mvhd[0] == 1 and len(mvhd) >= 36:
            ts, dur = struct.unpack(">I", mvhd[20:24])[0], struct.unpack(">Q", mvhd[24:32])[0]
        else:
            ts, dur = struct.unpack(">II", mvhd[12:20])
        duration = dur / ts if ts else 0.0
    for typ, body in _boxes(moov):
        if typ != "trak":
            continue
        t = _mp4_track(body)
        if not t["kind"]:
            continue
        tags = {}
        if t["lang"] != "und":
            tags["language"] = t["lang"]
        if t["name"] and not t["name"].lower().endswith("handler") and "handler" not in t["name"].lower():
            tags["handler_name"] = t["name"]
        s = {"index": len(streams), "codec_type": t["kind"], "codec_name": t["codec"], "tags": tags,
             "disposition": {}}
        if t["kind"] == "video":
            s.update(width=t["w"], height=t["h"])
        elif t["kind"] == "audio":
            s["channels"] = t["ch"]
        streams.append(s)
    if not streams:
        return None
    fmt = {"format_name": "mov,mp4,m4a,3gp,3g2,mj2", "tags": {}}
    if duration > 0:
        fmt["duration"] = str(duration)
    return {"streams": streams, "format": fmt, "_explicit_duration": duration > 0}


def mp4_layout(path):
    """
    Where is the MP4 'moov' (track info) relative to what is already downloaded?
      "ok"   - moov is complete in the file
      "more" - moov starts but is cut off (need more of the start)
      "tail" - a huge 'mdat' runs past the end, so moov is at the END of the file
      None   - not an MP4/MOV
    Lets the bot jump straight to the tail instead of downloading megabytes of video.
    """
    try:
        total = os.path.getsize(path)
        with open(path, "rb") as f:
            head = f.read(12)
            if len(head) < 12 or head[4:8] != b"ftyp":
                return None
            pos = 0
            while pos + 8 <= total:
                f.seek(pos)
                hdr = f.read(16)
                size, typ = struct.unpack(">I4s", hdr[:8])
                hl = 8
                if size == 1 and len(hdr) >= 16:
                    size = struct.unpack(">Q", hdr[8:16])[0]
                    hl = 16
                elif size == 0:
                    size = total - pos
                if size < hl:
                    return None
                if typ == b"moov":
                    return "ok" if pos + size <= total else "more"
                if typ == b"mdat" and pos + size > total:
                    return "tail"
                pos += size
            return "more"
    except Exception:
        return None


def parse(path):
    """Try Matroska first, then MP4. Returns ffprobe-style dict or None."""
    return parse_mkv(path) or parse_mp4(path)
