"""Followed playlists: songs that are added to a playlist on YouTube later download by themselves.

Each followed playlist is checked every 6 hours while the player runs (the first time shortly after it
starts). The same rules as on the Find page: never a video twice, and a song you have already is taken from
your library (into the player's playlist, if it has one). A song that's taken off the playlist on YouTube
stays in your library. Kept in followed.json:

    {"lists": [{"id", "url", "name", "app_playlist" (the player's playlist, or ""), "known" (every video id
                 seen in it), "count", "cover", "checked" (time), "new" (songs since you last looked), "error"}]}
"""

import json
import os
import time

from . import lookup

EVERY = 6 * 3600        # seconds between two checks of a playlist
AGAIN = 3600            # after a check that went wrong (no internet, say)
FIRST = 2 * 60 * 1000   # ms after the start before the first look
LOOK = 10 * 60 * 1000   # ms between looks at what's due


class Followed:
    def __init__(self, plugin):
        self.plugin, self.api = plugin, plugin.api
        self.lists = self._load()
        self.checking = None        # the id of the playlist that's being checked now
        self._waiting = []          # ids to check after that one
        self.api.after(FIRST, self._timer)

    # ------------------------------------------------------------ the file
    @property
    def _path(self):
        return os.path.join(self.api.data_dir, "followed.json")

    def _load(self):
        try:
            with open(self._path, encoding="utf-8") as f:
                lists = json.load(f)["lists"]
            return [dict(entry, known=list(entry["known"])) for entry in lists
                    if all(k in entry for k in ("id", "url", "name", "known"))]
        except FileNotFoundError:
            return []
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.api.log(f"can't read the followed playlists: {exc!r}")
            return []

    def save(self):
        try:
            os.makedirs(self.api.data_dir, exist_ok=True)
            with open(self._path + ".tmp", "w", encoding="utf-8") as f:
                json.dump({"lists": self.lists}, f, ensure_ascii=False, indent=1)
            os.replace(self._path + ".tmp", self._path)
        except OSError as exc:
            self.api.log(f"can't save the followed playlists: {exc!r}")

    def _changed(self):
        self.save()
        if self.plugin.window is not None:
            self.plugin.window.refresh_followed()

    # ------------------------------------------------------------ following
    def get(self, list_id):
        return next((entry for entry in self.lists if entry["id"] == list_id), None)

    def follow(self, url, list_id, name, songs, app_playlist):
        """Follow this playlist from now on; songs: what's in it now (the user chose from those already)."""
        entry = self.get(list_id)
        if entry is None:
            entry = {"id": list_id, "new": 0}
            self.lists.append(entry)
        cover = next((s["cover"] for s in songs if s.get("cover")), "")
        entry.update(url=url, name=name, app_playlist=app_playlist, count=len(songs), cover=cover,
                     known=list(dict.fromkeys([*entry.get("known", ()), *(s["id"] for s in songs)])),
                     checked=time.time(), error="")
        self._changed()

    def stop(self, list_ids):
        self.lists = [entry for entry in self.lists if entry["id"] not in list_ids]
        self._waiting = [i for i in self._waiting if i not in list_ids]
        self._changed()

    def seen(self):
        """The user looked at the Followed page: the "new" marks go."""
        if any(entry.get("new") for entry in self.lists):
            for entry in self.lists:
                entry["new"] = 0
            self.save()

    # ------------------------------------------------------------ checking
    def _timer(self):
        now = time.time()
        due = [entry["id"] for entry in self.lists
               if now - entry.get("checked", 0) >= (AGAIN if entry.get("error") else EVERY)]
        if due:
            self.check(due)
        self.api.after(LOOK, self._timer)

    def check(self, list_ids=None):
        """Look at these playlists now (None: all of them), one after the other."""
        for list_id in [e["id"] for e in self.lists] if list_ids is None else list_ids:
            if list_id != self.checking and list_id not in self._waiting:
                self._waiting.append(list_id)
        self._next()
        if self.plugin.window is not None:
            self.plugin.window.refresh_followed()

    def _next(self):
        if self.checking is not None:
            return
        while self._waiting:
            entry = self.get(self._waiting.pop(0))
            if entry is not None:
                break
        else:
            return
        if not self.plugin.folder or self.plugin.updating:
            return                          # (no folder yet, or yt-dlp is being updated: next time)
        self.checking = url_id = entry["id"]
        url = entry["url"]

        def done(songs, error):
            self.checking = None
            entry = self.get(url_id)
            if entry is not None:
                if error is not None:
                    entry["error"] = str(error) if isinstance(error, lookup.Failed) else lookup.explain(str(error))
                    entry["checked"] = time.time()
                    self.api.log(f"followed playlist {entry['name']!r}: {entry['error']}")
                    self._changed()
                else:
                    self.plugin.asked._when_known(lambda: self._found(entry, songs))
            self._next()
        self.api.run_in_background(lambda: lookup.look_all("playlist", url), done)

    def _found(self, entry, songs):
        if self.get(entry["id"]) is not entry:
            return                          # no longer followed
        known = set(entry["known"])
        new = [s for s in songs if s["id"] not in known]
        entry.update(known=[*entry["known"], *(s["id"] for s in new)], count=len(songs),
                     checked=time.time(), error="")
        if new:
            entry["new"] = entry.get("new", 0) + len(new)
            # (The name stays as it was when it was followed, also if it's renamed on YouTube: it's the folder.)
            self._take(entry, songs, new)
            text = f"{len(new)} new song{'' if len(new) == 1 else 's'} from {entry['name']}"
            self.api.flash(f"YouTube: {text}")
            self.api.notify("YouTube", text)
        self._changed()

    def _take(self, entry, songs, new):
        """New songs: from the library if they're there, or else downloaded; into the player's playlist."""
        count, have, get = max(len(songs), max((s["list_count"] for s in songs), default=0)), [], []
        for song in new:
            self.plugin.tidy(song)
            song.update(playlist=entry["name"], number=song["index"], count=count,
                        app_playlist=entry["app_playlist"])
            found = self.plugin.owned.find(song)
            if found is not None and os.path.isfile(found[1]):
                have.append((song["number"], found[1]))
            else:
                get.append(song)
        if have and entry["app_playlist"]:
            self.plugin.place(entry["app_playlist"], have)
        if get:
            self.plugin.add_downloads(get)
