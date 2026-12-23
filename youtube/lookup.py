"""Finding songs on YouTube. A search asks YouTube Music first (MusicSearch: the
real songs, with their album) and regular YouTube as well, and SoundCloud (1.4.0); links go to yt-dlp
(Lookup). yt-dlp runs as a separate program: that keeps the
player smooth, can be cancelled at any moment, and an update of yt-dlp works
without restarting the player."""

import functools
import io
import json
import os
import queue
import re
import subprocess
import sys
import threading
import urllib.request
from urllib.parse import parse_qs, urlsplit

from .titles import artist_keys, key, same_song, song_key

SEARCH_RESULTS = 15     # on regular YouTube; YouTube Music gives 20
MIX_SONGS = 25          # mixes ("radio") never end
COVER_WORKERS = 4
COVER_SIZE = 720        # of the cover that's saved in a song
HOSTS = ("youtube.com", "youtu.be", "youtube-nocookie.com")
SOUNDCLOUD = ("soundcloud.com",)
SC_OTHER = ("you", "discover", "stream", "search", "upload", "settings", "pages", "charts", "terms-of-use", "messages")


def sc_id(link):
    """The id of a song on SoundCloud, from its link: "sc_" and the path (also as it's saved in a downloaded file)."""
    path = (urlsplit(link).path if "://" in link else link).strip("/").lower()
    return "sc_" + re.sub(r"[^a-z0-9-]+", "_", path)


def link_of(song):
    """Where a song is: its page on SoundCloud, or the video on YouTube."""
    return song.get("url") or f"https://www.youtube.com/watch?v={song['id']}"


def _soundcloud(link):
    """(kind, value) of a link to SoundCloud: a song ("video", as for YouTube), a set or someone's songs ("playlist")."""
    url = urlsplit(link)
    parts = [p for p in url.path.split("/") if p]
    if not parts or parts[0].lower() in SC_OTHER:
        return "other", link
    base = "https://soundcloud.com/" + "/".join(parts)
    if len(parts) == 2 and parts[1] not in ("tracks", "sets", "albums", "likes", "reposts", "popular-tracks"):
        return "video", base
    return "playlist", base


def parse(text):
    """What was typed: (kind, value, playlist link or None).
    kind: "video", "playlist", "search", "other" (a link that's no use here) or None (nothing).
    A video link that's part of a playlist has the playlist as the third one."""
    text = " ".join(text.split())
    if not text:
        return None, "", None
    first = text.split()[0]
    is_link = first.lower().startswith(("http://", "https://"))
    if not is_link and (" " in text or "/" not in text):
        return "search", text, None
    link = first if is_link else "https://" + first
    try:
        url = urlsplit(link)
        host = (url.hostname or "").lower()
    except ValueError:
        return "other", text, None
    if any(host == h or host.endswith("." + h) for h in SOUNDCLOUD):
        if host.startswith("on."):             # a short link: yt-dlp follows it
            return "video", link, None
        kind, value = _soundcloud(link)
        return kind, value, None
    if not any(host == h or host.endswith("." + h) for h in HOSTS):
        return ("other" if is_link else "search"), text, None
    query = parse_qs(url.query)
    parts = [p for p in url.path.split("/") if p]
    video = query.get("v", [""])[0]
    if host.endswith("youtu.be") and parts:
        video = parts[0]
    elif len(parts) > 1 and parts[0] in ("shorts", "live", "embed", "v"):
        video = parts[1]
    playlist = query.get("list", [""])[0]
    if playlist in ("WL", "LL", "LM"):      # Watch later and Liked: only with an account
        playlist = ""
    whole = None
    if playlist.startswith("RD") and not playlist.startswith("RDCLAK") and video:
        whole = f"https://www.youtube.com/watch?v={video}&list={playlist}"
    elif playlist:
        whole = f"https://www.youtube.com/playlist?list={playlist}"
    if video:
        return "video", f"https://www.youtube.com/watch?v={video}", whole
    if whole:
        return "playlist", whole, None
    if parts and parts[0] not in ("watch", "playlist", "feed", "results"):
        return "playlist", link, None       # a channel, or an album on YouTube Music
    return "other", text, None


def is_youtube_link(text):
    return len(text) < 500 and len(text.split()) == 1 and parse(text)[0] in ("video", "playlist")


def is_mix(url):
    return "list=RD" in url and "list=RDCLAK" not in url     # RDCLAK: YouTube Music's own playlists


class Lookup:
    """One question to yt-dlp. Puts in `results`, from its own thread:
        ("song", self, song)   for each song found, as soon as it's known
        ("done", self, error)  at the end; error is text, or None
    song: id, title, artist, album, length (seconds or None), cover (link),
    list (playlist title), music (is it a real song, not just a video?),
    cover_from ("music": album art, or "video": thumbnail), cover_checked (is there
    nothing better on YouTube Music?). Titles of videos are as they are on YouTube;
    plugin.py tidies them up. Also, if it's there: album_id, track; and from a playlist:
    list_id, index and list_count (its place, and how many there are)."""

    def __init__(self, kind, value, results, site="youtube"):
        self.results = results
        self.cancelled = False
        self.left_out = 0           # private and deleted videos
        self._process = None
        self._lock = threading.Lock()
        args = ["--flat-playlist", "-j"]
        if kind == "search":
            value = f"{'scsearch' if site == 'soundcloud' else 'ytsearch'}{SEARCH_RESULTS}:{value}"
        elif kind == "video":
            args.append("--no-playlist")
        elif is_mix(value):
            args += ["--playlist-end", str(MIX_SONGS)]
        self._command = [sys.executable, "-m", "yt_dlp", "--ignore-config", "--no-warnings",
                         "--socket-timeout", "15", *args, "--", value]
        threading.Thread(target=self._run, daemon=True, name="youtube-lookup").start()

    def cancel(self):
        with self._lock:
            self.cancelled = True
            if self._process is not None and self._process.poll() is None:
                self._process.kill()

    def _run(self):
        error = None
        try:
            with self._lock:
                if self.cancelled:
                    return
                process = self._process = subprocess.Popen(
                    self._command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE, encoding="utf-8", errors="replace",
                    env=dict(os.environ, PYTHONUTF8="1"),
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            errors = []
            reader = threading.Thread(target=lambda: errors.extend(process.stderr), daemon=True)
            reader.start()
            found = False
            for line in process.stdout:
                song = self._song(line)
                if song is not None:
                    found = True
                    self.results.put(("song", self, song))
            process.wait()
            reader.join(2)
            if not found and errors:
                error = explain("".join(errors))
        except Exception as exc:
            error = f"Couldn't start yt-dlp: {exc}"
        self.results.put(("done", self, error))

    def _song(self, line):
        try:
            data = json.loads(line)
        except ValueError:
            return None
        video, title = data.get("id"), data.get("title")
        page = data.get("webpage_url") or ""
        if "soundcloud.com/" in page and title:
            return self._soundcloud_song(data, page)
        if not video or len(video) != 11:
            return None                     # a channel or playlist among the results
        if not title or title in ("[Private video]", "[Deleted video]"):
            self.left_out += 1
            return None
        channel = data.get("channel") or data.get("uploader") or ""
        # For one link, yt-dlp knows the artists and album if the record company put it online.
        artists = ", ".join(dict.fromkeys(data.get("artists") or ())) if data.get("track") else ""
        song = {"id": video, "title": data.get("track") or title,
                "artist": artists or channel.removesuffix(" - Topic"), "album": data.get("album") or "",
                "length": data.get("duration"), "cover": f"https://i.ytimg.com/vi/{video}/mqdefault.jpg",
                "list": data.get("playlist_title") or "", "music": bool(data.get("track")),
                "cover_from": "video", "cover_checked": False, "list_id": data.get("playlist_id") or "",
                "index": data.get("playlist_index"), "list_count": data.get("playlist_count") or 0}
        if song["list_id"].startswith("OLAK5uy"):       # an album on YouTube Music
            song.update(music=True, album=song["list"].removeprefix("Album - "), track=song["index"])
        if data.get("chapters"):
            song["chapters"] = chapters_from(data["chapters"])
        return song

    @staticmethod
    def _soundcloud_song(data, page):
        pictures = [t for t in data.get("thumbnails") or () if t.get("url")]
        best = max(pictures, key=lambda t: (t.get("width") or 0, "t500x500" in t["url"]), default={})
        song = {"id": sc_id(page), "url": page, "site": "soundcloud", "title": data.get("track") or data["title"],
                "artist": data.get("artist") or data.get("uploader") or "", "album": "", "length": data.get("duration"),
                "cover": best.get("url", ""), "list": data.get("playlist_title") if data.get("playlist_webpage_url", "").startswith("http") else "",
                "music": False, "cover_from": "video", "cover_checked": True, "list_id": "",
                "index": data.get("playlist_index"), "list_count": data.get("playlist_count") or 0}
        if data.get("chapters"):
            song["chapters"] = chapters_from(data["chapters"])
        return song


LONG = 600                  # seconds: a song this long may be a mix with chapters
SHORTEST_PART = 20          # seconds: shorter chapters (an intro) don't count


def chapters_from(found):
    """[{"title", "start", "end"}] of what yt-dlp tells, or [] if they aren't songs (fewer than 2)."""
    chapters = []
    for n, part in enumerate(found or (), 1):
        try:
            start, end = float(part["start_time"]), float(part["end_time"])
        except (KeyError, TypeError, ValueError):
            continue
        if end - start >= SHORTEST_PART:
            chapters.append({"title": (part.get("title") or "").strip() or f"Part {n}", "start": start, "end": end})
    return chapters if len(chapters) > 1 else []


def find_chapters(song, wait=60):
    """The chapters of one song (for a background thread): [] if it has none."""
    command = [sys.executable, "-m", "yt_dlp", "--ignore-config", "--no-warnings", "--no-playlist", "--skip-download",
               "--socket-timeout", "15", "--print", "%(chapters)j", "--", link_of(song)]
    try:
        done = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", errors="replace",
                              env=dict(os.environ, PYTHONUTF8="1"), timeout=wait,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise Failed("It takes too long to answer.") from None
    try:
        return chapters_from(json.loads(done.stdout.strip().splitlines()[-1]))
    except (ValueError, IndexError):
        return []


class Failed(Exception):
    """Looking something up didn't work; the text is for the user."""


def look_all(kind, value, wait=60):
    """Everything yt-dlp finds, at once (for a background thread). Raises Failed."""
    results, songs = queue.Queue(), []
    looking = Lookup(kind, value, results)
    while True:
        try:
            what, _lookup, found = results.get(timeout=wait)
        except queue.Empty:
            looking.cancel()
            raise Failed("YouTube takes too long to answer.") from None
        if what == "done":
            if not songs:
                raise Failed(found or "This video isn't available (anymore).")
            return songs
        songs.append(found)


def _find(data, wanted):
    """Every value of `wanted`, anywhere in YouTube's deeply nested answer."""
    if isinstance(data, dict):
        for k, value in data.items():
            if k == wanted:
                yield value
            else:
                yield from _find(value, wanted)
    elif isinstance(data, list):
        for value in data:
            yield from _find(value, wanted)


def _ask_music(what, **question):
    """YouTube Music's answer to a "search" or "browse" question."""
    body = {"context": {"client": MusicSearch.CLIENT}, **question}
    request = urllib.request.Request(MusicSearch.URL + what + "?prettyPrint=false", json.dumps(body).encode(), {
        "Content-Type": "application/json", "User-Agent": "Mozilla/5.0",
        "Origin": "https://music.youtube.com"})
    with urllib.request.urlopen(request, timeout=15) as reply:
        return json.load(reply)


def search_music(text):
    """Songs on YouTube Music (takes about half a second)."""
    data = _ask_music("search", query=text, params=MusicSearch.ONLY_SONGS)
    songs = (MusicSearch._song(row) for row in _find(data, "musicResponsiveListItemRenderer"))
    return [song for song in songs if song is not None]


def find_album(name, artist):
    """The link to this album on YouTube Music (a playlist), or None. The same name, and the same artist if
    there's one like that."""
    data = _ask_music("search", query=f"{artist} {name}".strip(), params=MusicSearch.ONLY_ALBUMS)
    wanted, artists, best = key(name), artist_keys(artist), None
    for row in _find(data, "musicResponsiveListItemRenderer"):
        try:
            title, about = (_text(column["musicResponsiveListItemFlexColumnRenderer"]["text"])
                            for column in row["flexColumns"][:2])
        except (KeyError, TypeError, ValueError):
            continue
        album_id = next((i for i in _find(row.get("navigationEndpoint"), "browseId") if str(i).startswith("MPREb")), None)
        found = key(title)
        if not album_id or not found or not wanted or (found != wanted and found not in wanted and wanted not in found):
            continue
        by = about.split("•")[1] if about.count("•") >= 1 else ""
        score = (found == wanted) * 2 + bool(artists & artist_keys(by))
        if best is None or score > best[0]:
            best = score, album_id
    if best is None:
        return None
    data = _ask_music("browse", browseId=best[1])
    playlist = next((p for p in _find(data, "playlistId") if str(p).startswith("OLAK5uy")), None)
    return f"https://www.youtube.com/playlist?list={playlist}" if playlist else None


def music_kind(video):
    """What YouTube Music says a video is: "song" (from the record company), "video" (an official music video),
    or "" (something that someone put online)."""
    data = _ask_music("next", videoId=video)
    for row in _find(data, "playlistPanelVideoRenderer"):
        if row.get("videoId") == video:
            kind = next(_find(row.get("navigationEndpoint"), "musicVideoType"), "")
            return {"MUSIC_VIDEO_TYPE_ATV": "song", "MUSIC_VIDEO_TYPE_OMV": "video",
                    "MUSIC_VIDEO_TYPE_OFFICIAL_SOURCE_MUSIC": "video"}.get(kind, "")
    return ""


def best_match(song, found):
    """The same song among `found`: from the same album if possible, and the closest in
    length; or None."""
    same = [f for f in found if f["cover"] and same_song(song, f)]
    return min(same, key=lambda f: (bool(song["album"]) and key(f["album"]) != key(song["album"]),
                                    abs((f["length"] or 0) - (song["length"] or 0))), default=None)


def _text(data):
    return "".join(run["text"] for run in (data or {}).get("runs", ()))


@functools.lru_cache(maxsize=64)        # a whole album asks for the same one
def album_details(album_id):
    """{"artist", "kind" ("Album", "Single" or "EP"), "year", "tracks": {song_key(title): number}}"""
    data = _ask_music("browse", browseId=album_id)
    head = next(_find(data, "musicResponsiveHeaderRenderer"), {})
    about = [part.strip() for part in _text(head.get("subtitle")).split("•")]
    tracks = {}
    for row in _find(next(_find(data, "musicShelfRenderer"), {}), "musicResponsiveListItemRenderer"):
        number = _text(row.get("index"))
        if number.isdigit():
            title = _text(row["flexColumns"][0]["musicResponsiveListItemFlexColumnRenderer"]["text"])
            tracks.setdefault(song_key(title), int(number))
    return {"artist": _text(head.get("straplineTextOne")), "kind": about[0] if about else "",
            "year": next((a for a in about if re.fullmatch(r"\d{4}", a)), ""), "tracks": tracks}


class MusicSearch:
    """A search for songs on YouTube Music, by the same road its website uses.
    Reports like Lookup does. (yt-dlp can search there too, but only gets titles.)"""

    URL = "https://music.youtube.com/youtubei/v1/"
    CLIENT = {"clientName": "WEB_REMIX", "clientVersion": "1.20261201.01.00", "hl": "en"}
    ONLY_SONGS = "EgWKAQIIAWoKEAkQBRAKEAMQBA=="
    ONLY_ALBUMS = "EgWKAQIYAWoKEAkQBRAKEAMQBA=="
    left_out = 0

    def __init__(self, text, results):
        self.results = results
        self.cancelled = False
        self._text = text
        threading.Thread(target=self._run, daemon=True, name="youtube-music-search").start()

    def cancel(self):
        self.cancelled = True           # its answer is ignored

    def _run(self):
        error = None
        try:
            for song in search_music(self._text):
                self.results.put(("song", self, song))
        except Exception as exc:
            error = explain(str(exc) or type(exc).__name__)
        self.results.put(("done", self, error))

    @staticmethod
    def _song(row):
        try:
            video = row["playlistItemData"]["videoId"]
            title, about = ([run for run in column["musicResponsiveListItemFlexColumnRenderer"]["text"]["runs"]]
                            for column in row["flexColumns"][:2])
        except (KeyError, TypeError, ValueError):
            return None                 # can't be played here, or something that isn't a song
        # The second line: artist(s) • album • length, the first two with links.
        parts = [[]]
        for run in about:
            if run["text"].strip() == "•":
                parts.append([])
            else:
                parts[-1].append(run)
        artists = [run["text"] for run in parts[0] if run["text"].strip() not in (",", "&")]
        album, album_id, length = "", "", None
        for part in parts[1:]:
            text = "".join(run["text"] for run in part)
            link = next((i for i in _find(part, "browseId") if str(i).startswith("MPREb")), None)
            if link:
                album, album_id = text, link
            elif re.fullmatch(r"\d+(:\d\d)+", text):
                length = 0
                for number in text.split(":"):
                    length = length * 60 + int(number)
        covers = next(_find(row, "thumbnails"), None) or [{}]
        return {"id": video, "title": "".join(run["text"] for run in title), "artist": ", ".join(artists),
                "album": album, "album_id": album_id, "length": length, "cover": covers[-1].get("url", ""), "list": "", "music": True,
                "cover_from": "music", "cover_checked": True}


BLOCKED = "YouTube is blocking requests for now. Try again later."
TOO_MANY = "Too many requests. Try again in a while."
OFFLINE = "Can't reach YouTube. Is the internet working?"
# Going on with the other songs is no use then.
FOR_ALL = (BLOCKED, TOO_MANY, OFFLINE)
PROBLEMS = (
    (("private video",), "This video is private."),
    (("confirm your age", "age-restricted"), "This video needs a YouTube login (age check)."),
    (("not a bot",), BLOCKED),
    (("too many requests", "http error 429"), TOO_MANY),
    (("in your country",), "This video is blocked in your country."),
    (("getaddrinfo", "failed to resolve", "timed out", "unreachable", "connection refused"), OFFLINE),
    (("does not exist",), "This playlist doesn't exist, or it's private."),
    (("unavailable", "has been removed", "not available"), "This video isn't available (anymore)."),
    (("no module named",), "yt-dlp isn't installed."),
)


def explain(text):
    """yt-dlp's error in plain words."""
    low = text.lower()
    for words, message in PROBLEMS:
        if any(w in low for w in words):
            return message
    lines = [l for l in text.splitlines() if l.startswith("ERROR")] or text.strip().splitlines()
    return lines[-1].removeprefix("ERROR: ")[:200] if lines else "Something went wrong."


def _full_size(url):
    """Links to the cover in good quality, best first."""
    if "googleusercontent.com" in url or "ggpht.com" in url:
        return [re.sub(r"=w\d+-h\d+.*$", f"=w{COVER_SIZE}-h{COVER_SIZE}-l90-rj", url), url]
    if "i.ytimg.com/vi/" in url:
        return [url.rsplit("/", 1)[0] + name for name in ("/maxresdefault.jpg", "/hq720.jpg")] + [url]
    return [url]


def load_cover(source, size, full=True):
    """A square PIL image of this size from a link or file: what isn't square is cropped
    around the centre. full: start from the good quality, not the small preview."""
    from PIL import Image, ImageOps
    if not source.startswith("https://"):
        with Image.open(source) as image:
            return ImageOps.fit(ImageOps.exif_transpose(image).convert("RGB"), (size, size))
    links = _full_size(source) if full else [source]
    for link in links:
        try:
            with urllib.request.urlopen(link, timeout=10) as reply:
                image = Image.open(io.BytesIO(reply.read(10_000_000))).convert("RGB")
            return ImageOps.fit(image, (size, size))
        except Exception:
            if link == links[-1]:
                raise


class Covers:
    """Fetches small square covers in the background: `results` gets (link, PIL image)."""

    def __init__(self, size):
        self.size = size
        self.results = queue.Queue()
        self._wanted = queue.LifoQueue()    # what's on screen now goes first
        self._asked = set()
        self._closed = False
        for _ in range(COVER_WORKERS):
            threading.Thread(target=self._work, daemon=True, name="youtube-covers").start()

    def want(self, source):
        if source not in self._asked:
            self._asked.add(source)
            self._wanted.put(source)

    def close(self):
        self._closed = True
        for _ in range(COVER_WORKERS):
            self._wanted.put(None)

    def _work(self):
        while not self._closed:
            source = self._wanted.get()
            if source is None:
                return
            try:
                self.results.put((source, load_cover(source, self.size, full=False)))
            except Exception:
                pass                        # no cover: the empty square stays
