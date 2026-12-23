"""Which songs are there already? Two ways to know:

    the same video      its link is saved in the file (also by earlier yt-dlp downloads)
    the same names      title and artist are those of a song in the library; that may
                        still be another version, so it's only a "maybe"

Remixes, live versions and covers have it in their title, so they count as other songs.
"""

import json
import os

from . import titles


def video_of(path):
    """The id of the YouTube video (or song on SoundCloud, see lookup.sc_id) an MP3 was made from, or None."""
    from mutagen.id3 import ID3
    try:
        tags = ID3(path)
    except Exception:
        return None
    for name in ("TXXX:purl", "TXXX:comment"):
        link = str(tags.get(name) or "")
        if "youtu" in link and "v=" in link:
            return link.rsplit("v=", 1)[1][:11]
        if "soundcloud.com/" in link:
            from .lookup import sc_id
            return sc_id(link)
    return None


class Owned:
    def __init__(self, plugin):
        self.plugin = plugin
        self.ready = False
        self.stale = True           # the library changed since
        self._busy = False
        self._videos = {}           # video id -> path
        self._names = {}            # song_key(title) -> [(artist keys, length, path)]
        self._added = []            # (song, path): downloaded while the list was being made

    @property
    def busy(self):
        return self._busy

    def refresh(self, done):
        """Make the list again in the background if something changed; then done()."""
        if self._busy or not self.stale:
            return
        self._busy, self.stale = True, False
        self._added = []
        songs, folder = self.plugin.api.songs(), self.plugin.folder
        cache_path = os.path.join(self.plugin.api.data_dir, "videos.json")

        def finished(result, error):
            self._busy = False
            if error is None:
                self._videos, self._names = result
                self.ready = True
                for song, path in self._added:
                    self._remember(song, path)
                done()
        self.plugin.api.run_in_background(lambda: (self._read_videos(folder, cache_path),
                                                   self._read_names(songs)), finished)

    @staticmethod
    def _read_videos(folder, cache_path):
        """Looks in the download folder. The links are kept, so next time it's quick."""
        try:
            with open(cache_path, encoding="utf-8") as f:
                cache = json.load(f)
        except (OSError, ValueError):
            cache = {}
        seen, videos = {}, {}
        for where, _folders, names in os.walk(folder) if folder else ():
            for name in names:
                if not name.lower().endswith(".mp3"):
                    continue
                path = os.path.join(where, name)
                try:
                    stat = os.stat(path)
                except OSError:
                    continue
                stamp = [int(stat.st_mtime), stat.st_size]
                known = cache.get(path)
                video = known[2] if known and known[:2] == stamp else video_of(path)
                seen[path] = stamp + [video]
                if video:
                    videos.setdefault(video, path)
        if seen != cache:
            os.makedirs(os.path.dirname(cache_path), exist_ok=True)
            with open(cache_path + ".tmp", "w", encoding="utf-8") as f:
                json.dump(seen, f, ensure_ascii=False)
            os.replace(cache_path + ".tmp", cache_path)
        return videos

    @staticmethod
    def _read_names(songs):
        names = {}
        for song in songs:
            # As it's written, and tidied: older files are often called "Artist - Song (Official Video)".
            forms = {(song["artist"], song["title"]), titles.split(song["title"], song["artist"])}
            for artist, title in forms:
                key, artists = titles.song_key(title), titles.artist_keys(artist)
                if key and artists:
                    names.setdefault(key, []).append((artists, song["length"], song["path"]))
        return names

    def _remember(self, song, path):
        self._videos[song["id"]] = path
        self._names.setdefault(titles.song_key(song["title"]), []).append(
            (titles.artist_keys(song["artist"]), song["length"], path))

    def add(self, song, path):
        """A song was just downloaded."""
        self._added.append((song, path))
        self._remember(song, path)

    def video(self, video):
        """The file made from this very video, or None."""
        path = self._videos.get(video)
        return path if path and os.path.isfile(path) else None

    def find(self, song, near=None):
        """("same", path), ("maybe", path) or None. near: how many seconds a "maybe" may differ in length."""
        path = self.video(song["id"])
        if path:
            return "same", path
        artists = titles.artist_keys(song["artist"])
        found = [(abs((length or 0) - (song["length"] or 0)), path)
                 for keys, length, path in self._names.get(titles.song_key(song["title"]), ()) if keys & artists
                 and (near is None or not length or not song["length"] or abs(length - song["length"]) <= near)]
        for _difference, path in sorted(found):     # closest in length first
            if os.path.isfile(path):
                return "maybe", path
        return None
