"""The block with downloads for the player's window: the songs that are busy, how far they are, and what's next."""

import re
import tkinter as tk
from tkinter import font as tkfont

FAILED = "#e5484d"
LOOK_AGAIN = 300         # milliseconds
ORDER = ("busy", "failed", "waiting", "done")
SHORTER = {"Making an MP3…": "Converting…"}


class DownloadsBlock:
    def __init__(self, plugin, block):
        self.plugin, self.api, self.block = plugin, plugin.api, block
        self.rows = []           # the parts of each place for a song: see _make_row()
        self._shown = None       # what's drawn now
        frame, fonts = block.frame, self.api.fonts()
        self.view = tk.Frame(frame)      # with the rows
        self.scroll = block.scroll(self.draw)
        self.message = tk.Label(frame, font=fonts["normal"], justify="left", anchor="nw", bd=0, padx=0, pady=0)
        self.problem = tk.Label(frame, font=fonts["small"], anchor="w", bd=0, padx=0, pady=0)
        self.again = tk.Button(frame, font=fonts["small"], relief="flat", bd=0, highlightthickness=0, takefocus=0,
                               cursor="hand2", command=self._again)
        self._look()

    def _look(self):
        """The list, the size, the font and the theme can all change at any time."""
        self.draw()
        self.block.after(LOOK_AGAIN, self._look)

    @staticmethod
    def _progress(song):
        """(how far from 0 to 1, what to say)"""
        status, detail = song["status"], song.get("detail") or ""
        if status == "busy":
            percent = re.search(r"(\d+)%", detail)
            if percent:
                return int(percent[1]) / 100, percent[0]
            return float(detail in ("Making an MP3…", "Saving…")), SHORTER.get(detail, detail)
        return {"done": (1.0, "Done"), "failed": (0.0, "Failed")}.get(status, (0.0, "Waiting"))

    def draw(self):
        frame, colors = self.block.frame, self.api.colors()
        width, height = frame.winfo_width(), frame.winfo_height()
        if width < 40 or height < 10:
            return                       # not on the screen yet
        fonts = {name: tkfont.nametofont(font, frame) for name, font in self.api.fonts().items()}
        lines = fonts["normal"].metrics("linespace"), fonts["small"].metrics("linespace")
        songs = self.plugin.downloads
        count = {status: sum(s["status"] == status for s in songs) for status in ORDER}
        paused = self.plugin.downloader.paused if count["waiting"] else ""
        failed = next((s.get("detail") or "" for s in songs if s["status"] == "failed"), "")
        # In a wide block each song is one line, otherwise the bar goes below the title.
        wide = width >= 480
        row = lines[0] + 7 if wide else sum(lines) + 10
        low = height < row               # only room for a title, and how far it is
        if low:
            row = height
        strip = lines[1] + 14 if (paused or count["failed"]) else 0
        if strip and height < strip + row:
            strip = 0
        room = height - strip
        left = self.scroll.fit(0, 0, width, room, len(songs) * row, row)
        offset = self.scroll.offset
        first = offset // row
        shown = sorted(songs, key=lambda s: ORDER.index(s["status"]))[first:-(-(offset + room) // row)]
        rows = [(s["title"], s["artist"], s["status"], *self._progress(s)) for s in shown]
        state = (width, height, lines, fonts["normal"].actual("family"), rows, left, offset, count, paused, failed, self.block.bg, colors)
        if state == self._shown:
            return
        self._shown = state
        self.block.info(f"{count['done']} of {len(songs)} song{'' if len(songs) == 1 else 's'}" if songs else "")

        self.view.configure(bg=self.block.bg)
        self.view.place(x=0, y=0, width=left, height=room)
        while len(self.rows) < len(rows):
            self.rows.append(self._make_row())
        for i, parts in enumerate(self.rows):
            if i >= len(rows):
                parts["row"].place_forget()
                continue
            parts["row"].place(x=0, y=(first + i) * row - offset, width=left, height=row)
            self._fill(parts, rows[i], left, row, lines, wide, low, colors)
        if rows:
            self.message.place_forget()
        else:
            self.message.configure(text="No downloads", bg=self.block.bg, fg=colors["MUTED"])
            self.message.place(x=0, y=0 if low else 2, width=width)
        if strip:
            text = "Go on" if paused else "Try again"
            button = fonts["small"].measure(text) + 24
            self.again.configure(text=text, bg=colors["TRACK_BG"], fg=colors["FG"], activebackground=colors["MUTED"],
                                 activeforeground=colors["FG"])
            self.again.place(x=width - button, y=height - strip + 4, width=button, height=strip - 4)
            why = f"Paused: {paused}" if paused else f"{count['failed']} failed" + (f": {failed}" if failed else "")
            self.problem.configure(text=self.block.short(why, self.api.fonts()["small"], width - button - 10),
                                   bg=self.block.bg, fg=FAILED)
            self.problem.place(x=0, y=height - strip + 4, width=width - button - 10, height=strip - 4)
        else:
            self.again.place_forget()
            self.problem.place_forget()

    # ------------------------------------------------------------ one song
    def _make_row(self):
        fonts = self.api.fonts()
        row = tk.Frame(self.view)
        track = tk.Frame(row)
        return {"row": row, "track": track, "bar": tk.Frame(track),
                "title": tk.Label(row, font=fonts["normal"], anchor="w", bd=0, padx=0, pady=0),
                "artist": tk.Label(row, font=fonts["normal"], anchor="w", bd=0, padx=0, pady=0),
                "status": tk.Label(row, font=fonts["small"], anchor="e", bd=0, padx=0, pady=0)}

    def _fill(self, parts, song, width, height, lines, wide, low, colors):
        title, artist, status, part, text = song
        bg, fonts = self.block.bg, self.api.fonts()
        normal, small = (tkfont.nametofont(fonts[name], self.block.frame) for name in ("normal", "small"))
        right = small.measure("Trying again…") + 4
        bar = width // 3 if wide else width - right - 10
        room = width - bar - right - 32 if wide else width - right - 10 if low else width
        top = max(0, (height - lines[0]) // 2) if wide or low else 2
        parts["row"].configure(bg=bg)
        name = self.block.short(title, fonts["normal"], room)
        parts["title"].configure(text=name, bg=bg, fg=colors["FG"])
        used = min(room, normal.measure(name) + 2)
        middle = top + (lines[0] // 2 if wide or low else lines[0] + 2 + lines[1] // 2)
        parts["title"].place(x=0, y=top, width=used, height=lines[0])
        left = room - used
        if artist and left > 50:
            parts["artist"].configure(text=self.block.short(f" · {artist}", fonts["normal"], left), bg=bg, fg=colors["MUTED"])
            parts["artist"].place(x=used, y=top, width=left, height=lines[0])
        else:
            parts["artist"].place_forget()
        parts["track"].configure(bg=colors["TRACK_BG"])
        if low and not wide:
            parts["track"].place_forget()
        else:
            parts["track"].place(x=room + 16 if wide else 0, y=middle - 2, width=bar, height=4)
        parts["bar"].configure(bg=colors["ACCENT"])
        if part > 0:
            parts["bar"].place(x=0, y=0, relwidth=part, height=4)
        else:
            parts["bar"].place_forget()
        parts["status"].configure(text=self.block.short(text, fonts["small"], right), bg=bg,
                                  fg=FAILED if status == "failed" else colors["MUTED"])
        parts["status"].place(x=width - right, y=middle - lines[1] // 2, width=right, height=lines[1])

    def _again(self):
        self.plugin.retry()
        self.draw()
