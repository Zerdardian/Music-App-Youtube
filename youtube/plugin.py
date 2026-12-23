"""YouTube plugin: find songs with yt-dlp and put them on a download list.

    lookup.py   what was typed (link, playlist or search) and asking yt-dlp about it
    titles.py   artist and title from a video's title, spelled like in the library
    downloads.py  fetching songs, and saving them with their details and cover (and cutting out talking)
    owned.py    which songs are there already
    editor.py   the window to change a song's details and cover
    updates.py  the installed yt-dlp, and updating it
    asked.py    songs that another plugin asks for with a link (requests in Twitch chat)
    follow.py   followed playlists: their new songs download by themselves
    listen.py   Listen first: 30 seconds of a song before downloading it
    layout.py   where each song is saved in the download folder
    block.py    the block with downloads in the player's window
    window.py   the tool in the Tools panel: Find, Downloads and Followed
"""

import json
import os
import re

from . import lookup, titles, updates
from .asked import Asked
from .block import DownloadsBlock
from .downloads import CUTS, Downloader
from .follow import Followed
from .listen import Listener
from .owned import Owned
from .settings import SettingsPage
from .window import YouTubeWindow


class YouTube:
    """What stays while the plugin is on, also when its tool isn't made yet."""

    def __init__(self, api):
        self.api = api
        self.window = None
        self.settings_page = None   # its page in Settings, while that's open
        self.updating = False   # yt-dlp is being updated: nothing may use it
        self.downloads = []     # song dicts from lookup.py, plus "status" (see window.STATUS)
        self.downloader = Downloader(self)
        self.owned = Owned(self)
        self.asked = Asked(self)
        self._places = {}       # playlist name -> {path: its number}, for songs placed this time
        self._spelling = None   # how artists are written in the library; made when needed
        self._cover_queue = []  # (song, callback): waiting for a look on YouTube Music
        self._finding = False
        self._saving = False
        api.on("library_changed", self._library_changed)
        self.settings = {"folder": "", "make_playlist": True, "cut": False, "cut_parts": list(CUTS),
                         **api.load_settings({})}
        self.followed = Followed(self)
        self.listener = Listener(self)

    # ------------------------------------------------------------ the list, kept for next time
    @property
    def _queue_path(self):
        return os.path.join(self.api.data_dir, "queue.json")

    def load_queue(self):
        """Songs that weren't finished last time. They go on once the player has started up."""
        try:
            with open(self._queue_path, encoding="utf-8") as f:
                saved = json.load(f)
            songs = [s for s in saved["songs"] if all(k in s for k in (
                "id", "title", "artist", "album", "length", "cover", "cover_from", "cover_checked", "music"))]
            self._places = {name: dict(places) for name, places in saved["places"].items()}
        except FileNotFoundError:
            return
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            self.api.log(f"can't read the saved list: {exc!r}")
            return
        for song in songs:
            if song.get("status") != "failed":
                song["status"], song["detail"] = "waiting", ""
        self.downloads = songs
        if songs:
            self.api.after(3000, self._resume)

    def _resume(self):
        if self.owned.ready or not self.folder:
            self.downloader.start()
            return
        self.owned.refresh(self._owned_known)
        self.api.after(2000, self._resume)      # wait for it: some may be there already

    def _owned_known(self):
        if self.window is not None:
            self.window.mark_owned()

    def queue_changed(self):
        """Save the list, in a moment (a lot can change at once)."""
        self.show_count()
        if not self._saving:
            self._saving = True
            self.api.after(400, self.save_queue)

    def save_queue(self):
        self._saving = False
        songs = [s for s in self.downloads if s["status"] != "done"]
        names = {s.get("app_playlist") for s in songs}
        try:
            if not songs:
                if os.path.exists(self._queue_path):
                    os.remove(self._queue_path)
                return
            os.makedirs(self.api.data_dir, exist_ok=True)
            with open(self._queue_path + ".tmp", "w", encoding="utf-8") as f:
                json.dump({"songs": songs, "places": {n: p for n, p in self._places.items() if n in names}},
                          f, ensure_ascii=False, indent=1)
            os.replace(self._queue_path + ".tmp", self._queue_path)
        except OSError as exc:
            self.api.log(f"can't save the list: {exc!r}")

    def retry(self, videos=None):
        """Failed songs (these, or all) back in line; also goes on after a pause."""
        for song in self.downloads:
            if song["status"] == "failed" and (videos is None or song["id"] in videos):
                song["status"], song["detail"] = "waiting", ""
        self.downloader.paused = ""
        if self.window is not None:
            self.window.refresh_downloads()
        self.queue_changed()
        self.downloader.start()

    def update_ytdlp(self):
        self.updating = True

        def done(version, error):
            self.updating = False
            self.api.log(f"yt-dlp updated to {version}" if error is None else f"updating yt-dlp failed: {error}")
            if self.settings_page is not None:
                self.settings_page.updated(version, error)
            self.downloader.start()
        self.api.run_in_background(updates.update, done)

    # ------------------------------------------------------------ settings
    @property
    def folder(self):
        """Where downloads go, or "" until someone has chosen it (see layout.py for what's in it)."""
        return self.settings["folder"]

    def suggested_folder(self):
        """A YouTube folder that's already in a music folder, or else a new one there."""
        folders = self.api.music_folders() or [os.path.expanduser("~\\Music")]
        for music in folders:
            try:
                found = sorted(e.name for e in os.scandir(music)
                               if e.is_dir() and e.name.lower().startswith("youtube"))
            except OSError:
                continue
            if found:
                return os.path.join(music, found[0])
        return os.path.join(folders[0], "YouTube")

    def in_library(self):
        """Is the download folder in one of the player's music folders?"""
        folder = os.path.normcase(os.path.abspath(self.folder))
        for music in self.api.music_folders():
            music = os.path.normcase(os.path.abspath(music)).rstrip("\\")
            if folder == music or folder.startswith(music + "\\"):
                return True
        return False

    def change(self, **settings):
        if settings.get("folder", self.folder) != self.folder:
            self.owned.stale = True
        self.settings.update(settings)
        self.api.save_settings(self.settings)

    def cut_for(self, song):
        """SponsorBlock's categories to cut out of this song: only from videos, if that's turned on."""
        if not self.settings["cut"] or song.get("music"):
            return []
        return [c for name in self.settings["cut_parts"] if name in CUTS for c in CUTS[name]]

    # ------------------------------------------------------------ details
    def _library_changed(self):
        self._spelling = None
        self.owned.stale = True         # made again at the next search

    def tidy(self, song):
        """Clean up what came from YouTube: the title of a video, the artist's spelling."""
        if self._spelling is None:
            self._spelling = titles.Spelling(self.api.artists())
        if not song["music"]:
            song["video_title"] = song["title"]
            song["artist"], song["title"] = titles.split(song["title"], song["artist"], self._spelling.names)
        song["artist"] = self._spelling.fix(song["artist"]) or "Unknown artist"
        song["found_album"] = song["album"]     # to see if it's changed by hand
        return song

    def find_cover(self, song, found=None):
        """Look for this song's album art on YouTube Music, in the background, one song at a
        time. Without it the (cropped) video thumbnail stays. Then found(song)."""
        self._cover_queue.append((song, found))
        self._next_cover()

    def _next_cover(self):
        if self._finding or not self._cover_queue:
            return
        song, found = self._cover_queue.pop(0)
        wanted = dict(song)

        def work():
            return lookup.best_match(wanted, lookup.search_music(f"{wanted['artist']} {wanted['title']}"))

        def done(match, error):
            self._finding = False
            if not song["cover_checked"]:
                self.use_cover(song, match)
            if found is not None:
                found(song)
            if self.window is not None:
                self.window.refresh_song(song)
            self.queue_changed()
            self._next_cover()
        if song["cover_checked"]:
            done(None, None)
        else:
            self._finding = True
            self.api.run_in_background(work, done)

    @staticmethod
    def use_cover(song, match):
        if match is not None:
            song["cover"], song["cover_from"] = match["cover"], "music"
            if song["album"] and titles.key(match["album"]) == titles.key(song["album"]):
                song["album_id"] = match["album_id"]
        song["cover_checked"] = True

    # ------------------------------------------------------------ window and list
    def open(self):
        """The tool in the player's Tools panel."""
        self.api.open_tool()

    def make_tool(self, host):
        self.window = YouTubeWindow(self, host)
        return self.window

    def find_song(self, paths):
        """Right-click a song › Find on YouTube…: a search for its artist and title."""
        song = self.api.song(paths[0])
        if song is not None:
            self.open()
            if self.window is not None:
                self.window.find_text(f"{song['artist']} {song['title']}".strip())

    def find_album(self, paths):
        """Right-click an album › Find the rest on YouTube…"""
        songs = [s for s in map(self.api.song, paths) if s is not None]
        if songs:
            self.open()
            if self.window is not None:
                self.window.find_album(songs)

    def show_count(self):
        """How many songs are still to be downloaded: next to the tool's name and on the Tools button."""
        host = self.api.tool()
        if host is not None:
            host.set_count(sum(s["status"] in ("waiting", "busy") for s in self.downloads))

    def make_settings(self, host):
        self.settings_page = SettingsPage(self, host)
        return self.settings_page

    def add_downloads(self, songs, first=False):
        """Put songs on the list and start downloading; returns how many are new. A song that's
        ready or failed can be added again (if its file is still there, that one is used).
        first: somebody is waiting for them, so they go before the others (also if they're on the list already)."""
        old = {s["id"]: s for s in self.downloads}
        new, moved = [], []
        for song in songs:
            listed = old.get(song["id"])
            if listed is not None:
                if listed["status"] == "waiting" and first:
                    self.downloads.remove(listed)
                    listed["asked"] = True
                    moved.append(listed)
                    continue
                if listed["status"] in ("waiting", "busy"):
                    continue
                self.downloads.remove(listed)
            new.append(dict(song, status="waiting", asked=first))
        at = len(self.downloads)
        if first:
            at = next((i for i, s in enumerate(self.downloads) if s["status"] == "waiting" and not s.get("asked")), at)
        self.downloads[at:at] = moved + new
        for song in new:
            if not song["cover_checked"]:
                self.find_cover(song)
        if self.window is not None:
            self.window.refresh_downloads()
        self.queue_changed()
        if new or moved:
            self.downloader.paused = ""
        self.downloader.start()
        return len(new)

    def remove_downloads(self, videos):
        for video in videos:
            self.downloader.cancel(video)
        self.downloads[:] = [s for s in self.downloads if s["id"] not in videos]
        for video in videos:
            self.asked.failed(video, "")
        self.queue_changed()

    def fix_artist(self, artist):
        if self._spelling is None:
            self._spelling = titles.Spelling(self.api.artists())
        return self._spelling.fix(artist)

    def status_changed(self, song):
        self.show_count()
        if self.window is not None:
            self.window.update_status(song)

    def downloaded(self, song, path):
        """A song is finished: into the library, and its playlist. (A mix that was split at its chapters: a list of paths,
        which go together as an album.)"""
        if isinstance(path, list):
            self.api.add_songs(path)
            if path:
                self.owned.add(song, path[0])
                self.asked.downloaded(song["id"], path[0])
            if self.window is not None:
                self.window.mark_owned()
            return
        self.api.add_songs([path])
        self.owned.add(song, path)
        self.asked.downloaded(song["id"], path)
        if song.get("app_playlist"):
            self.place(song["app_playlist"], [(song.get("number"), path)])
        if self.window is not None:
            self.window.mark_owned()

    def place(self, name, songs):
        """Put songs [(number, path)] in this playlist of the player, in the order of their
        numbers; without a number at the end."""
        tracks = self.api.get_playlist(name) or []
        places = self._places.setdefault(name, {})

        def number_of(path):
            if path in places:
                return places[path]
            # Downloaded for this playlist before: the number is in its name.
            found = re.match(r"(\d+) - ", os.path.basename(path))
            in_folder = os.path.basename(os.path.dirname(os.path.dirname(path))) == "playlist"
            return int(found.group(1)) if found and in_folder else None
        for number, path in sorted(songs, key=lambda s: s[0] or 0):
            if path in tracks:
                continue
            if number is None:
                tracks.append(path)
                continue
            places[path] = number
            later = (i for i, p in enumerate(tracks) if (number_of(p) or 0) > number)
            tracks.insert(next(later, len(tracks)), path)
        self.api.save_playlist(name, tracks)


_plugin = None


def activate(api):
    global _plugin
    _plugin = YouTube(api)
    _plugin.load_queue()
    api.add_tool("YouTube", _plugin.make_tool)
    _plugin.show_count()
    api.add_settings(["YouTube"], _plugin.make_settings)
    api.add_block("downloads", "YouTube downloads", lambda block: DownloadsBlock(_plugin, block), place="below", height=118)
    api.add_song_menu_item("Find on YouTube…", _plugin.find_song, when=lambda paths: len(paths) == 1)
    api.add_song_menu_item("Find the rest on YouTube…", _plugin.find_album,
                           when=lambda paths: bool(paths and (_plugin.api.song(paths[0]) or {}).get("album")),
                           albums="only")


def deactivate(api):
    if _plugin is not None:
        if _plugin.window is not None:
            _plugin.window.close()
        _plugin.asked.close()
        _plugin.listener.stop(tell=False)
        _plugin.downloader.cancel_all()
        _plugin.save_queue()        # what was busy starts again next time
