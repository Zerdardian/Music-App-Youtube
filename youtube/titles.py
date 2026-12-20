"""Artist and title from a video's title: "Daft Punk - Around The World (Official
Video) [4K]" by "DaftPunkVEVO" becomes Daft Punk, Around The World. Words that
tell versions apart (remix, live, cover, remastered, feat.) stay."""

import re
import unicodedata

# About the video, not about the song.
_JUNK = re.compile(
    r"\b(?:official|officiel|oficial|music\s+video|lyrics?\s+video|videoclip|video|clip|lyrics?|letra|"
    r"visuali[sz]er|audio|m\s?/\s?v|mv|pv|hd|hq|uhd|4k|8k|\d{3,4}p|\d\d\s?fps|"
    r"(?:eng(?:lish)?|romaji|spanish)\s+subs?(?:titles?)?|with\s+lyrics|full\s+song)\b", re.IGNORECASE)
# Says nothing by itself once the junk is gone: "(Official Video Remastered 2009)".
_EMPTY = re.compile(r"^(?:remaster(?:ed)?|music|new|the|in|with|and|full|\d{4}|[^\w]|\s)*$", re.IGNORECASE)
_GROUP = re.compile(r"\(([^()]*)\)|\[([^\[\]]*)\]|【([^【】]*)】")
# The same words without brackets, at the end.
_TAIL = re.compile(r"[\s\-–—|/:,]*\b(?:official\s+(?:(?:music|lyrics?|hd|4k)\s+)*(?:video|audio|visuali[sz]er)"
                   r"|(?:music|lyrics?)\s+video|official|lyrics|audio|hd|hq|4k|mv|m/v)\s*$", re.IGNORECASE)
_DASH = re.compile(r"\s+[-–—―]\s+")
_QUOTED = re.compile(r"^(.{1,60}?)\s*[「『](.+?)[」』]\s*(.*)$")
_CHANNEL = re.compile(r"\s*(?:-\s*topic|vevo|official(?:\s+(?:channel|youtube|music|artist))*|\band \d+ more)\s*$",
                      re.IGNORECASE)
_FEAT = re.compile(r"\s*[(\[]?\s*\b(?:feat\.?|ft\.?|featuring)\s.*$", re.IGNORECASE)


def key(text):
    """For comparing names: "DECO*27" is "Deco＊27", "AC/DC" is "ACDC"."""
    return "".join(c for c in unicodedata.normalize("NFKC", text or "").casefold() if c.isalnum())


def _clean_group(match):
    inside = next(g for g in match.groups() if g is not None)
    rest, found = _JUNK.subn(" ", inside)
    if not found:
        return match.group(0)
    rest = " ".join(rest.split()).strip(" -–|/,")
    if _EMPTY.match(rest):
        return " "
    return match.group(0)[0] + rest + match.group(0)[-1]


def clean_title(text):
    """A title without the words about the video."""
    start = text = " ".join(text.split())
    text = re.sub(r"(?:\s+#\w+)+\s*$", "", text)
    text = _GROUP.sub(_clean_group, text)
    # "Song | Official Video | Label": only the parts that say something about the song.
    parts = re.split(r"\s+[|｜]\s*|\s*[|｜]\s+", text)
    text = " | ".join([parts[0]] + [p for p in parts[1:] if p and not _JUNK.search(p)])
    for _ in range(3):
        text = _TAIL.sub("", text)
    text = re.sub(r"\s+[-–—|/,]+$", "", " ".join(text.split())).strip(" |/,")
    if len(text) > 2 and text[0] in "\"“'" and text[-1] in "\"”'" and text[0] not in text[1:-1]:
        text = text[1:-1].strip()
    return text or start


def clean_channel(name):
    name = " ".join(name.split())
    for _ in range(2):
        shorter = _CHANNEL.sub("", name)
        name = shorter if shorter else name
    return name


def split(video_title, channel, known=()):
    """(artist, title) of a video. known: keys of the artists in the library."""
    channel = clean_channel(channel)
    text = clean_title(video_title)
    quoted = _QUOTED.match(text)
    if quoted and not _DASH.search(quoted.group(1)) and quoted.group(1).strip():
        return quoted.group(1).strip(), " ".join((quoted.group(2) + " " + quoted.group(3)).split())
    parts = _DASH.split(text, maxsplit=1)
    if len(parts) < 2 and ": " in text:         # "Artist: Song", if that's surely an artist
        left = text.split(": ", 1)[0]
        if key(left) and (key(left) == key(channel) or key(left) in known):
            parts = text.split(": ", 1)
    if len(parts) < 2 or not key(parts[0]) or not key(parts[1]):
        return channel, text
    left, right = parts[0].strip(), parts[1].strip()
    owner = key(channel)
    # "Song - Artist" is rare: only when the channel or library says so.
    if key(left) != owner and (key(right) == owner or (key(right) in known and key(left) not in known)):
        left, right = right, left
    return left, clean_title(right)


class Spelling:
    """Writes artists the way they're written in the library."""

    def __init__(self, names):
        self.names = {}
        for name in names:
            if key(name):
                self.names.setdefault(key(name), name)

    def fix(self, artist):
        whole = self.names.get(key(artist))
        if whole:
            return whole
        return ", ".join(self.names.get(key(part), part) for part in
                         (p.strip() for p in artist.split(",")) if part)


def song_key(title):
    """For comparing titles: without "(feat. X)" and "(Remastered 2011)"."""
    return key(re.sub(r"[(\[][^)\]]*remaster[^)\]]*[)\]]", "", _FEAT.sub("", title), flags=re.IGNORECASE))


def artist_keys(artist):
    """The separate artists in a name, for comparing."""
    text = re.sub(r"\s(?:&|x|and|feat\.?|ft\.?|featuring)\s", ",", artist or "", flags=re.IGNORECASE)
    return {key(a) for a in text.split(",")} - {""}


def same_song(song, other):
    """Is this the same recording, as far as the names tell? Remixes, live versions
    and covers have it in their title, so those only match each other."""
    title = song_key(song["title"])
    return (bool(title) and title == song_key(other["title"])
            and bool(artist_keys(song["artist"]) & artist_keys(other["artist"])))
