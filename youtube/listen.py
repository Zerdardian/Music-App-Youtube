"""Listen first: 30 seconds of a song from YouTube, without downloading it into the library.

yt-dlp fetches only that piece (from about the middle: 1:00, earlier in a short song) as a WAV file; the
player plays it on its own output and volume (api.listen), and pauses the music meanwhile. One at a time.
The file is gone as soon as it's playing: the player keeps the sound in memory.
"""

import os
import shutil
import subprocess
import sys
import threading
import time

from . import lookup

SECONDS = 30
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def start_of(length):
    """Where the piece starts, in seconds."""
    if not length:
        return 0
    return 60 if length >= 120 else int(length // 3)


class Listener:
    """state: "" (nothing), "loading" or "playing"; song: the one it's about. The plugin's window is told
    of each change (listen_changed)."""

    def __init__(self, plugin):
        self.plugin, self.api = plugin, plugin.api
        self.folder = os.path.join(self.api.data_dir, "listen")
        shutil.rmtree(self.folder, ignore_errors=True)     # left from last time
        self.state, self.song, self.error = "", None, ""
        self.started = 0.0          # time.monotonic() when it began to play
        self.length = SECONDS       # how long the piece is
        self._turn = 0              # each start is a new turn: what an older one finds is thrown away
        self._process = None
        self._lock = threading.Lock()

    def start(self, song):
        self.stop(tell=False)
        self._turn += 1
        turn = self._turn
        self.state, self.song, self.error = "loading", song, ""
        self._changed()
        begin = start_of(song.get("length"))
        end = begin + SECONDS if not song.get("length") else min(begin + SECONDS, song["length"])
        self.length = max(1, end - begin)
        path = os.path.join(self.folder, f"{turn}.wav")
        os.makedirs(self.folder, exist_ok=True)
        self.api.run_in_background(lambda: self._fetch(song["id"], begin, end, path),
                                   lambda result, error: self._fetched(turn, path, error))

    def _fetch(self, video, begin, end, path):
        command = [sys.executable, "-m", "yt_dlp", "--ignore-config", "--no-playlist", "--no-warnings", "--quiet",
                   "--socket-timeout", "15", "--js-runtimes", "node", "--js-runtimes", "deno",
                   "-f", "bestaudio/best", "--download-sections", f"*{begin}-{end}",
                   "-x", "--audio-format", "wav", "--postprocessor-args", "ExtractAudio:-ar 44100 -ac 2",
                   "-o", path[:-4] + ".%(ext)s", "--", f"https://www.youtube.com/watch?v={video}"]
        with self._lock:
            self._process = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                encoding="utf-8", errors="replace", env=dict(os.environ, PYTHONUTF8="1"), creationflags=NO_WINDOW)
            process = self._process
        try:
            errors = process.communicate(timeout=120)[1]
        except subprocess.TimeoutExpired:
            process.kill()
            raise lookup.Failed("YouTube takes too long to answer.") from None
        if not os.path.isfile(path):
            raise lookup.Failed(lookup.explain(errors) if errors.strip() else "It can't be played.")

    def _fetched(self, turn, path, error):
        if turn != self._turn:          # stopped, or another one began
            self._remove(path)
            return
        if error is not None:
            self.state, self.error = "", str(error) if isinstance(error, lookup.Failed) else "It can't be played."
        elif self.api.listen(path, self._ended, SECONDS):
            self.state, self.started = "playing", time.monotonic()
        else:
            self.state, self.error = "", "It can't be played."
        self._remove(path)              # (it's in memory now)
        self._changed()

    def _ended(self):
        if self.state == "playing":
            self.state, self.song = "", None
            self._changed()

    def stop(self, tell=True):
        """Stop loading or playing."""
        self._turn += 1
        with self._lock:
            if self._process is not None and self._process.poll() is None:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(self._process.pid)],
                               capture_output=True, creationflags=NO_WINDOW)
            self._process = None
        was = self.state
        self.state, self.song = "", None
        self.api.stop_listening()
        if tell and was:
            self._changed()

    def position(self):
        """Seconds into the piece."""
        return min(self.length, time.monotonic() - self.started) if self.state == "playing" else 0

    def _remove(self, path):
        try:
            os.remove(path)
        except OSError:
            pass

    def _changed(self):
        if self.plugin.window is not None:
            self.plugin.window.listen_changed()
