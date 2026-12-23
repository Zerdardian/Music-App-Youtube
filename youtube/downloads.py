"""Downloads songs: two at a time, each on its own thread.

A song is fetched and made into an MP3 by yt-dlp and ffmpeg in a temporary folder,
gets its details and cover, and only then moves to its place in the download
folder (see layout.py), or into the folder of an album in the library that it
completes. So there's never half a song in the library.

Parts of a music video that aren't the song (talking, an intro, sponsors) can be cut
out with SponsorBlock: parts that other people marked. yt-dlp does that too.

A long mix with chapters can be one song, or a song for each chapter ("split", 1.4.0): those go into one album
folder named after the mix, with the chapter names as titles ("chapter_titles", if the user changed them).
"""

import io
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time

from . import layout, lookup
from .owned import video_of
from .titles import key, song_key

AT_ONCE = 2
TRIES = 4               # YouTube sometimes refuses a download; asking again mostly helps
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class Cancelled(Exception):
    pass


class Refused(Exception):
    """YouTube said no this time."""


class Problem(Exception):
    """Something went wrong; the text is for the user."""


class NoSponsorBlock(Exception):
    """SponsorBlock didn't answer: the song is fetched without cutting."""


# The parts that can be cut out, as SponsorBlock calls them: what's ticked in Settings -> its categories.
CUTS = {"talking": ("music_offtopic",), "intro": ("intro",), "outro": ("outro",),
        "sponsors": ("sponsor", "selfpromo", "interaction")}
CUT_WORDS = {"music_offtopic": "talking", "intro": "intro", "outro": "outro"}       # the rest: "sponsors"


def fmt_cut(seconds):
    minutes, seconds = divmod(round(seconds), 60)
    return f"{minutes}:{seconds:02}"


def cut_text(cut):
    """What a download says about the parts that were cut out: cut is {category: seconds}."""
    seconds = sum(cut.values())
    if seconds < 0.5:
        return "nothing to cut out"
    words = list(dict.fromkeys(CUT_WORDS.get(c, "sponsors") for c in cut))
    if len(words) == 1:
        return f"{fmt_cut(seconds)} of {words[0]} cut out"
    return f"{fmt_cut(seconds)} cut out: " + ", ".join(words[:-1]) + " and " + words[-1]


class Job(threading.Thread):
    """One song. Puts in `results`:
        ("status", song id, text)          while it's busy
        ("cut", song id, {category: seconds})   what SponsorBlock cut out, before "done"
        ("done", song id, path)            the finished file (a list of them, for a mix that's split)
        ("failed", song id, text)          or why not (None: it was cancelled)
    cut: SponsorBlock's categories to cut out (none: nothing is cut)."""

    _moving = threading.Lock()

    def __init__(self, song, folder, temp, results, log, fix_artist, cut=()):
        super().__init__(daemon=True, name="youtube-download")
        self.song = dict(song)      # a copy: what it was when the download started
        self.cut = list(cut)
        self.folder, self.results, self.log = folder, results, log
        self.fix_artist = fix_artist            # spells an artist like the library does
        self.temp = os.path.join(temp, self.song["id"])
        self.cancelled = False
        self._process = None
        self._lock = threading.Lock()
        self.start()

    def cancel(self):
        with self._lock:
            self.cancelled = True
            if self._process is not None and self._process.poll() is None:
                # yt-dlp and the ffmpeg it may have started
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(self._process.pid)],
                               capture_output=True, creationflags=NO_WINDOW)

    def _tell(self, what, value):
        self.results.put((what, self.song["id"], value))

    def run(self):
        try:
            shutil.rmtree(self.temp, ignore_errors=True)
            os.makedirs(self.temp)
            self._tell("status", "Starting…")
            for attempt in range(1, TRIES + 1):
                try:
                    path, info = self._fetch()
                    break
                except NoSponsorBlock:
                    self.log(f"{self.song['id']}: SponsorBlock didn't answer: not cut")
                    self.cut = []
                    path, info = self._fetch()
                    break
                except Refused:
                    if attempt == TRIES:
                        raise Problem("YouTube refused the download. Updating yt-dlp may help.") from None
                    self._tell("status", "Trying again…")
                    for _ in range(attempt * 10):
                        self._check()
                        time.sleep(.1)
            if self.cut:
                self._tell("cut", info.get("cut", {}))
            self._tell("status", "Saving…")
            self._complete(info)
            self._check()
            if self._split():
                self._tell("done", self._save_parts())
                return
            self._write_tags(path)
            self._check()
            with Job._moving:           # two songs may want the same name
                target = self._move(path)
            self._tell("done", target)
        except Cancelled:
            self._tell("failed", None)
        except Problem as exc:
            self._tell("failed", str(exc))
        except OSError as exc:
            self.log(f"{self.song['id']}: {exc!r}")
            self._tell("failed", "The disk is full." if exc.errno == 28 else
                       f"Can't save it: {exc.strerror or exc}")
        except Exception as exc:
            self.log(f"{self.song['id']}: {exc!r}")
            self._tell("failed", f"Something went wrong: {exc}")
        finally:
            shutil.rmtree(self.temp, ignore_errors=True)

    def _check(self):
        if self.cancelled:
            raise Cancelled

    # ------------------------------------------------------------ the audio
    def _fetch(self):
        if shutil.which("ffmpeg") is None:
            raise Problem("ffmpeg isn't installed (needed to make MP3s).")
        command = [
            sys.executable, "-m", "yt_dlp", "--ignore-config", "--no-playlist", "--no-warnings",
            "--socket-timeout", "20", "--js-runtimes", "node", "--js-runtimes", "deno",
            "-f", "bestaudio/best", "-x", "--audio-format", "mp3", "--audio-quality", "320K",
            "--no-simulate", "--progress", "--newline",
            "--print", "before_dl:INFO %(.{track,artists,album,release_year,upload_date,live_status})j",
            "--progress-template", "download:PART %(progress.downloaded_bytes)s "
                                   "%(progress.total_bytes,progress.total_bytes_estimate)s",
            "-P", self.temp, "-o", "song.%(ext)s"]
        if self.cut and not self.song.get("url"):         # (SponsorBlock only knows YouTube)
            command += ["--sponsorblock-remove", ",".join(self.cut),
                        "--print", "after_move:CUT %(sponsorblock_chapters)j"]
        if self._split():
            command += ["--split-chapters", "-o", "chapter:part%(section_number)03d.%(ext)s"]
        command += ["--", lookup.link_of(self.song)]
        with self._lock:
            self._check()
            process = self._process = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                encoding="utf-8", errors="replace", env=dict(os.environ, PYTHONUTF8="1"),
                creationflags=NO_WINDOW)
        errors = []
        reader = threading.Thread(target=lambda: errors.extend(process.stderr), daemon=True)
        reader.start()
        info, shown = {}, None
        for line in process.stdout:
            word, _, rest = line.strip().partition(" ")
            text = None
            if word == "INFO":
                info = {**json.loads(rest), "cut": info.get("cut", {})}
            elif word == "CUT":
                info["cut"] = self._read_cut(rest)
            elif word == "PART":
                numbers = re.findall(r"[\d.]+", rest)
                if len(numbers) == 2 and float(numbers[1]):
                    percent = int(100 * float(numbers[0]) / float(numbers[1]))
                    text = f"Downloading {percent}%" if percent < 100 else "Making an MP3…"
            if text and text != shown:
                shown = text
                self._tell("status", text)
        process.wait()
        reader.join(2)
        self._check()
        path = os.path.join(self.temp, "song.mp3")
        if process.returncode or not os.path.isfile(path):
            self.log(f"{self.song['id']}: yt-dlp: " + "".join(errors)[-1500:])
            if "HTTP Error 403" in "".join(errors):
                raise Refused
            if self.cut and "sponsorblock" in "".join(errors).lower():
                raise NoSponsorBlock
            raise Problem(lookup.explain("".join(errors)))
        return path, info

    def _read_cut(self, text):
        """{category: seconds} from the parts yt-dlp cut out ("NA": none)."""
        try:
            parts = json.loads(text)
        except ValueError:
            return {}
        cut = {}
        for part in parts if isinstance(parts, list) else ():
            try:
                seconds = float(part["end_time"]) - float(part["start_time"])
            except (KeyError, TypeError, ValueError):
                continue
            if part.get("category") in self.cut and seconds > 0:
                cut[part["category"]] = cut.get(part["category"], 0) + seconds
        return cut

    def _split(self):
        return bool(self.song.get("split") and len(self.song.get("chapters") or ()) > 1)

    def _save_parts(self):
        """A song for each chapter, into one album folder named after the mix. Returns their paths."""
        song, chapters = self.song, self.song["chapters"]
        titles = song.get("chapter_titles") or [c["title"] for c in chapters]
        parts = sorted(n for n in os.listdir(self.temp) if re.fullmatch(r"part\d+\.mp3", n))
        if not parts:
            raise Problem("The chapters couldn't be cut.")
        artist, cover, paths = self._main_artist(), self._cover(), []
        for number, name in enumerate(parts, 1):
            self._check()
            title = titles[number - 1] if number <= len(titles) else f"Part {number}"
            path = os.path.join(self.temp, name)
            self._write_tags(path, title=title, album=song["title"], track=number, cover=cover, album_artist=artist)
            target = layout.song_path(self.folder, title, artist, song["title"], number, "", None, 0)
            with Job._moving:
                paths.append(self._place(path, target))
        return paths

    # ------------------------------------------------------------ details
    def _complete(self, info):
        """What's still missing: the album's details, the year and the cover."""
        song = self.song
        if song.get("url") or self._split():       # SoundCloud, or a mix: YouTube Music doesn't have those as songs
            song["year"] = song.get("year") or str(info.get("release_year") or (info.get("upload_date") or "")[:4])
            return
        # Playlists only tell the video's title. Now the real names are known, if the record
        # company put it online; they're better, unless the user changed them.
        if song.get("list") and info.get("track") and info.get("artists") and not song.get("edited"):
            song["title"] = info["track"]
            song["artist"] = self.fix_artist(", ".join(dict.fromkeys(info["artists"])))
            if info.get("album") and not song["album"]:
                song["album"] = song["found_album"] = info["album"]
        match = None
        if not song["cover_checked"] or (song["album"] and not song.get("album_id") and not song.get("track")):
            try:
                found = lookup.search_music(f"{song['artist']} {song['title']}")
                match = lookup.best_match(song, found)
            except Exception as exc:        # no reason to lose the song
                self.log(f"{song['id']}: YouTube Music: {exc!r}")
        if match is not None:
            if not song["cover_checked"]:
                song["cover"], song["cover_from"] = match["cover"], "music"
            if song["album"] and key(match["album"]) == key(song["album"]):
                song["album_id"] = match["album_id"]
        # Not if the album was changed by hand: then it isn't this one.
        if song.get("album_id") and key(song["album"]) == key(song.get("found_album", song["album"])):
            try:
                album = lookup.album_details(song["album_id"])
                song["year"] = album["year"]
                if not song.get("joins"):      # (it joins an album of the library: that one's artist stays)
                    song["album_artist"] = album["artist"] or song.get("album_artist")
                song["single"] = album["kind"] == "Single"
                song["track"] = song.get("track") or album["tracks"].get(song_key(song["title"]))
            except Exception as exc:
                self.log(f"{song['id']}: album: {exc!r}")
        song["year"] = song.get("year") or str(info.get("release_year") or (info.get("upload_date") or "")[:4])

    def _main_artist(self):
        """Whose folder it goes in: the album's artist, or the first one named."""
        album_artist = self.song.get("album_artist")
        return (self.fix_artist(album_artist) if album_artist else
                self.song["artist"].split(",")[0].strip() or self.song["artist"])

    def _cover(self):
        if not self.song["cover"]:
            return None
        try:
            image = lookup.load_cover(self.song["cover"], lookup.COVER_SIZE)
        except Exception as exc:
            self.log(f"{self.song['id']}: cover: {exc!r}")
            return None
        data = io.BytesIO()
        image.save(data, "JPEG", quality=90)
        return data.getvalue()

    def _write_tags(self, path, title=None, album=None, track=None, cover=None, album_artist=None):
        """(The others are for one chapter of a mix.)"""
        from mutagen.id3 import APIC, ID3, TALB, TDRC, TIT2, TPE1, TPE2, TRCK, TXXX
        song, link = self.song, lookup.link_of(self.song)
        tags = ID3()
        tags.add(TIT2(encoding=3, text=title or song["title"]))
        tags.add(TPE1(encoding=3, text=song["artist"]))
        tags.add(TPE2(encoding=3, text=album_artist or self._main_artist()))
        if album or song["album"]:
            tags.add(TALB(encoding=3, text=album or song["album"]))
        if track is None:
            track = song.get("number") if song.get("playlist") else song.get("track")
        if track:
            tags.add(TRCK(encoding=3, text=str(track)))
        if song["year"]:
            tags.add(TDRC(encoding=3, text=song["year"]))
        for name in ("purl", "comment"):        # as in the earlier downloads
            tags.add(TXXX(encoding=3, desc=name, text=link))
        cover = cover if title else self._cover()
        if cover:
            tags.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="Album cover", data=cover))
        tags.save(path, v2_version=4)

    # ------------------------------------------------------------ its place
    def _move(self, path):
        song = self.song
        album = "" if song.get("single") else song["album"]
        if song.get("into"):            # it completes an album of the library: next to its songs
            place = f"{song['track']:02} - " if song.get("track") else ""
            target = os.path.join(song["into"], place + layout.safe(song["title"], longest=100) + ".mp3")
        else:
            target = layout.song_path(
                self.folder, song["title"], song["artist"] if song.get("playlist") else self._main_artist(),
                album, song.get("track"), song.get("playlist", ""), song.get("number"), song.get("count", 0))
        return self._place(path, target)

    def _place(self, path, target):
        song = self.song
        if os.path.exists(target):
            if video_of(target) == song["id"] and not self._split():
                return target                   # this very song is there already
            stem, number = target[:-4], 2
            while os.path.exists(target):
                target = f"{stem} ({number}).mp3"
                number += 1
        os.makedirs(os.path.dirname(target), exist_ok=True)
        part = target + ".part"                 # it may be another drive: copying takes a moment
        try:
            shutil.copyfile(path, part)
            self._check()
            os.replace(part, target)
        except BaseException:
            if os.path.exists(part):
                os.remove(part)
            raise
        return target


class Downloader:
    """Keeps AT_ONCE songs of the list going. Everything here runs on the app's thread."""

    def __init__(self, plugin):
        self.plugin = plugin
        self.temp = os.path.join(plugin.api.data_dir, "temp")
        shutil.rmtree(self.temp, ignore_errors=True)        # left from last time
        self.results = queue.Queue()
        self.jobs = {}          # song id -> Job
        self._polling = False
        self.paused = ""        # why it doesn't go on with the next song (text), or ""
        self._counts = {"done": 0, "failed": 0}     # since the last time everything was ready

    def start(self):
        """Begin with songs that are waiting, if there's room."""
        if self.paused or self.plugin.updating:
            return
        for song in self.plugin.downloads:
            if not self.plugin.folder:
                break
            # (One more at once for a song that somebody asked for: those don't wait for the others.)
            if len(self.jobs) >= AT_ONCE + bool(song.get("asked")):
                continue
            if song["status"] == "waiting" and song["id"] not in self.jobs:
                path = self.plugin.owned.video(song["id"])
                if path:                # this very video is there: never download it twice
                    song["status"], song["detail"] = "done", "Already downloaded"
                    self.plugin.downloaded(song, path)
                    self.plugin.status_changed(song)
                    continue
                song["status"], song["detail"] = "busy", "Starting…"
                self.jobs[song["id"]] = Job(song, self.plugin.folder, self.temp, self.results,
                                            self.plugin.api.log, self.plugin.fix_artist, self.plugin.cut_for(song))
                self.plugin.status_changed(song)
        if self.jobs and not self._polling:
            self._polling = True
            self.plugin.api.after(150, self._poll)

    def cancel(self, video):
        if video in self.jobs:
            self.jobs[video].cancel()

    def cancel_all(self):
        for job in self.jobs.values():
            job.cancel()
        for job in self.jobs.values():
            job.join(3)         # it cleans up after itself

    def _poll(self):
        self._polling = False
        while True:
            try:
                what, video, value = self.results.get_nowait()
            except queue.Empty:
                break
            song = next((s for s in self.plugin.downloads if s["id"] == video), None)
            if what == "status":
                if song is not None:
                    song["detail"] = value
                    self.plugin.status_changed(song)
                continue
            if what == "cut":
                if song is not None:
                    song["cut"] = value
                continue
            job = self.jobs.pop(video)
            if song is not None and song["status"] != "busy":
                song = None                 # removed, and added again in the meantime
            if what == "done":
                self.plugin.downloaded(job.song, value)
                if song is not None:        # with the names it was saved under
                    song.update({k: job.song[k] for k in ("title", "artist", "album")})
            elif value:                     # (a cancelled one was told about right away)
                self.plugin.asked.failed(video, value)
            if song is not None:            # still on the list
                song["status"], song["detail"] = what, value if what == "failed" else ""
                if what == "done" and song.get("cut") is not None:
                    song["detail"] = "Done · " + cut_text(song.pop("cut"))
                self._counts[what] += 1
                if value in lookup.FOR_ALL:
                    self.paused = value
                    for other in self.plugin.downloads:     # (nobody keeps waiting for those)
                        if other["status"] == "waiting":
                            self.plugin.asked.failed(other["id"], value)
                self.plugin.status_changed(song)
                self.plugin.queue_changed()
        self.start()
        if self.jobs and not self._polling:         # paused, but others are still busy
            self._polling = True
            self.plugin.api.after(150, self._poll)
        elif not self.jobs and any(self._counts.values()):
            done, failed = self._counts["done"], self._counts["failed"]
            self._counts = {"done": 0, "failed": 0}
            self.plugin.api.flash(f"YouTube: {done} song{'' if done == 1 else 's'} downloaded"
                                  + (f", {failed} failed" if failed else ""))
