"""Songs that another plugin asks for with a link, such as requests in Twitch chat. Twitch gets to this with
api.shared("youtube", "ask").

The player's Better versions window (1.5.0) gets to "find_better" and "get_better": is a song that sounds poor on
YouTube Music, and download it even though the library has it already (the poor one).

A link to YouTube: the song is taken from YouTube Music if it's there, because a video often has talking or
sounds in it. A link to Spotify: only the names and the length come from there (no account needed), and then
the song is looked up on YouTube. A song that's in the library already isn't downloaded.
"""

import html
import json
import os
import re
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from . import lookup, titles

LINK = re.compile(r"(?:https?://)?(?:[a-z0-9-]+\.)*(?:youtube\.com|youtu\.be|spotify\.com|spotify\.link|soundcloud\.com)/\S+"
                  r"|spotify:track:\w+", re.IGNORECASE)
SPOTIFY_TRACK = re.compile(r"(?:^|/)track[/:]([A-Za-z0-9]{22})\b")
NEAR = 30               # seconds: more difference in length, and it's another version
WAIT = 60               # seconds for the player to read a new song


class Why(str):
    """Why a song can't be had, for who asked. code: which reason it is, so that another plugin can say it in its
    own words ("" for what YouTube said); title, artist: if it's about a song."""
    code = title = artist = ""

    @classmethod
    def made(cls, code, text, title="", artist=""):
        why = cls(text)
        why.code, why.title, why.artist = code, title, artist
        return why


ONE_SONG = Why.made("not_one", "That isn't a link to one song.")
WHOLE = Why.made("whole", "That's a whole album or playlist. Send a link to one song.")
NOT_MUSIC = Why.made("not_music", "That isn't a song on YouTube Music.")
NOT_YOUTUBE = Why.made("not_youtube", "That song isn't on YouTube.")
NOT_SPOTIFY = Why.made("not_spotify", "I can't find that song on Spotify.")
LIVE = Why.made("live", "That's a live stream, or I can't see how long it is.")
STOPPED = Why.made("stopped", "The download was stopped.")


class Problem(Exception):
    """The text (or Why) is for who asked."""


# ---------------------------------------------------------------- what's behind a link (these take a while)
def _page(url):
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "en"})
    with urllib.request.urlopen(request, timeout=15) as reply:
        return reply.geturl(), reply.read(3_000_000).decode("utf-8", "replace")


def spotify_song(link):
    """{"title", "artist", "length"} of a link to a song on Spotify."""
    try:
        if "spotify.link/" in link.lower():             # a short one: it goes on to the real one
            link, text = _page("https://spotify.link/" + link.split("/")[-1])
            found = SPOTIFY_TRACK.search(link) or SPOTIFY_TRACK.search(text)
        else:
            found = SPOTIFY_TRACK.search(link.split(":", 1)[1] if link.lower().startswith("spotify:") else link)
        if not found:
            raise Problem(ONE_SONG)
        song = _embedded(_page("https://open.spotify.com/embed/track/" + found[1])[1]) \
            or _described(_page("https://open.spotify.com/track/" + found[1])[1])
    except urllib.error.HTTPError:
        song = None
    except OSError:
        raise Problem("Can't reach Spotify right now.") from None
    if song is None:
        raise Problem(NOT_SPOTIFY)
    # "Song - 2011 Remaster" there is "Song (2011 Remaster)" elsewhere.
    song["title"] = re.sub(r"\s+-\s+([^-]*\bremaster\w*\b[^-]*)$", r" (\1)", song["title"], flags=re.IGNORECASE)
    return song


def _embedded(page):
    found = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.DOTALL)
    try:
        song = json.loads(found[1])["props"]["pageProps"]["state"]["data"]["entity"]
        artist = ", ".join(a["name"] for a in song["artists"])
        return {"title": song["name"], "artist": artist, "length": song["duration"] / 1000} if artist else None
    except (TypeError, KeyError, ValueError):
        return None


def _described(page):
    """The same from the ordinary page, in case the other one changes."""
    def about(name):
        found = re.search(rf'<meta (?:property|name)="{name}" content="([^"]*)"', page)
        return html.unescape(found[1]) if found else ""
    title, artist, length = about("og:title"), about("music:musician_description"), about("music:duration")
    return {"title": title, "artist": artist, "length": int(length)} if title and artist and length.isdigit() else None


def _look(kind, value):
    """Everything yt-dlp finds."""
    try:
        return lookup.look_all(kind, value)
    except lookup.Failed as exc:
        raise Problem(str(exc)) from None


class Request:
    """One song someone asked for. tell(what, value) is called on the app's thread: maybe "found" (title, artist, album, new;
    it's going to be downloaded), and then once "ready" (the path in the library) or "failed" (why)."""

    def __init__(self, asked, tell):
        self._asked, self._tell = asked, tell
        self.open, self.video = True, None
        self.new = False            # is it only downloaded for this? (Not if the user was downloading it already.)

    def tell(self, what, value):
        if self.open:
            self.open = what == "found"
            self._tell(what, value)

    def cancel(self):
        """Not wanted anymore."""
        self.open = False
        self._asked.leave(self)


class Asked:
    def __init__(self, plugin):
        self.plugin, self.api = plugin, plugin.api
        self._waiting = []          # Requests whose song is being downloaded
        self.api.share("ask", self.ask)
        self.api.share("find_better", self.find_better)          # (1.5.0, for the player's Better versions)
        self.api.share("get_better", self.get_better)

    def ask(self, text, tell, only_music=True, longest=0):
        """text: something with a link in it. only_music: only what YouTube Music has as a song. longest: in
        seconds (0: no limit). Returns a Request, or None if there's no link to YouTube, Spotify or SoundCloud."""
        link = LINK.search(text)
        if link is None:
            return None
        request = Request(self, tell)
        self._look_up(request, link[0], only_music, longest)
        return request

    # ------------------------------------------------------------ better versions (the player's window)
    def find_better(self, wanted, tell):
        """Is this song on YouTube Music? wanted: {"path", "title", "artist", "album", "length"} (the length of the whole
        song). Then tell(song, None) on the app's thread: song is None if it isn't there, or if the file was made from
        YouTube already (that's what YouTube has); or tell(None, why) if YouTube didn't answer."""
        path = wanted.get("path")

        def work():
            from .owned import video_of
            if path and path.lower().endswith(".mp3") and video_of(path):
                return None
            songs = lookup.search_music(f"{wanted['artist']} {wanted['title']}".strip())
            near = [s for s in songs if s["length"] and abs(s["length"] - (wanted["length"] or 0)) <= NEAR]
            return lookup.best_match({"album": "", **wanted}, near)

        def done(song, error):
            if error is not None:
                tell(None, lookup.explain(str(error)))
                return
            if song is not None:
                song = self.plugin.tidy(song)
                song = {k: song.get(k) for k in song}
            tell(song, None)
        self.api.run_in_background(work, done)

    def get_better(self, song, tell):
        """Download a song that find_better found, also if a song like it is in the library already. tell(what, value) as for
        ask(): "found", then "ready" (the path) or "failed" (why). Returns the Request."""
        request = Request(self, tell)
        if not self.plugin.folder:
            request.tell("failed", "no download folder was chosen in the YouTube plugin.")
            return request
        request.video = song["id"]
        self._waiting.append(request)
        request.new = bool(self.plugin.add_downloads([song], first=True))
        request.tell("found", {"title": song["title"], "artist": song["artist"], "album": song.get("album") or "",
                               "new": request.new})
        return request

    def _later(self, request, work, then):
        """then(what work() returned), unless that went wrong."""
        def done(result, error):
            if not request.open:
                return
            if error is None:
                then(result)
            else:
                request.tell("failed", error.args[0] if isinstance(error, Problem) else lookup.explain(str(error)))

        def quietly():              # (a Problem isn't something for the log)
            try:
                return work(), None
            except Problem as exc:
                return None, exc
        self.api.run_in_background(quietly, lambda result, error: done(*result) if error is None else done(None, error))

    def _look_up(self, request, link, only_music, longest):
        host = urlsplit(link if "://" in link else "https://" + link).hostname or "spotify"
        spotify, cloud = "spotify" in host, "soundcloud" in host

        def details():
            if spotify:
                return spotify_song(link)
            kind, value, _playlist = lookup.parse(link)
            if kind == "playlist" and "list=OLAK5uy" in value:      # an album: a single is one too
                songs = _look(kind, value)
                if len(songs) == 1:
                    return songs[0]
            if kind == "playlist":
                raise Problem(WHOLE)
            if kind != "video":
                raise Problem(ONE_SONG)
            return _look("video", value)[0]

        def on_music(wanted):
            if not spotify:
                wanted = self.plugin.tidy(wanted)
            if cloud:               # (SoundCloud is a site for songs: it's the song itself, not YouTube Music's)
                self._when_known(lambda: request.open and self._get(request, wanted, longest))
                return
            self._later(request, lambda: (wanted, self._find(wanted, spotify, only_music)), found)

        def found(result):
            wanted, song = result
            if song is None and spotify:
                request.tell("failed", NOT_YOUTUBE)
            elif song is None and only_music:
                request.tell("failed", NOT_MUSIC)
            else:
                if song is None or song is wanted:
                    song = wanted
                else:
                    song = self.plugin.tidy(song)
                self._when_known(lambda: request.open and self._get(request, song, longest))
        self._later(request, details, on_music)

    def _find(self, wanted, spotify, only_music):
        """The song to download, or None."""
        def near(songs, seconds):
            return [s for s in songs if not wanted["length"] or not s["length"]
                    or abs(s["length"] - wanted["length"]) <= seconds]
        kind = ""
        if not spotify:             # (the search doesn't always have the song from the link, so that isn't enough)
            try:
                kind = lookup.music_kind(wanted["id"])
            except (OSError, ValueError) as exc:
                self.api.log(f"{wanted['id']}: YouTube Music: {exc!r}")
        names = f"{wanted['artist']} {wanted['title']}"
        song = None
        for text in (names, f"{wanted['title']} {wanted['artist'].split(',')[0]}"):     # (the answer isn't always as good)
            songs = lookup.search_music(text)
            song = next((s for s in songs if s["id"] == wanted.get("id")), None)
            if song is None and kind == "song":
                song = wanted
            if song is None:        # (a music video can have a long beginning or end)
                song = lookup.best_match({"album": "", **wanted}, near(songs, NEAR if spotify else 4 * NEAR))
            if song is not None:
                break
        if song is None and kind == "video":
            song = wanted
        if song is None and spotify and not only_music:
            videos = near(_look("search", names), NEAR)
            for video in videos:
                video["artist"], video["title"] = titles.split(video["title"], video["artist"])
            song = next((v for v in videos if titles.same_song(wanted, v)), None)
        return song

    def _when_known(self, then, tries=150):
        """As soon as the plugin knows which songs are there already."""
        owned = self.plugin.owned
        owned.refresh(lambda: None)
        if tries and (owned.busy or not owned.ready):
            self.api.after(200, lambda: self._when_known(then, tries - 1))
        else:
            then()

    def _get(self, request, song, longest):
        there = self.plugin.owned.find(song, NEAR)
        path = there and os.path.normpath(there[1])
        if path and self.api.song(path) is not None:
            request.tell("ready", path)
        elif not song["length"]:
            request.tell("failed", LIVE)
        elif longest and song["length"] > longest:
            request.tell("failed", Why.made("too_long", f"{song['title']} is too long: {round(longest / 60)} minutes at most.",
                                                  song["title"], song["artist"]))
        elif not self.plugin.folder:
            request.tell("failed", "Songs can't be downloaded yet: no download folder was chosen.")
        else:
            request.video = song["id"]
            self._waiting.append(request)
            request.new = bool(self.plugin.add_downloads([song], first=True))
            request.tell("found", {"title": song["title"], "artist": song["artist"], "album": song.get("album") or "",
                                   "new": request.new})

    # ------------------------------------------------------------ what the downloader does
    def leave(self, request):
        """Stop a download that nobody waits for anymore."""
        if request in self._waiting:
            self._waiting.remove(request)
            others = [r for r in self._waiting if r.video == request.video]
            if others:
                others[0].new = others[0].new or request.new
            elif request.new:
                self.plugin.remove_downloads([request.video])
                if self.plugin.window is not None:
                    self.plugin.window.refresh_downloads()

    def _take(self, video):
        requests = [r for r in self._waiting if r.video == video]
        self._waiting = [r for r in self._waiting if r.video != video]
        return requests

    def downloaded(self, video, path, tries=WAIT * 5):
        """It's ready as soon as the player has read it too."""
        if not any(r.video == video for r in self._waiting):
            return
        path = os.path.normpath(path)
        if self.api.song(path) is not None:
            for request in self._take(video):
                request.tell("ready", path)
        elif tries:
            self.api.after(200, lambda: self.downloaded(video, path, tries - 1))
        else:
            self.failed(video, "The player can't read that song.")

    def failed(self, video, why):
        for request in self._take(video):
            request.tell("failed", why or STOPPED)

    def close(self):
        for video in {r.video for r in self._waiting}:
            self.failed(video, "")
