"""The small window to change a song's details and cover before downloading."""

import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageTk

from . import lookup

SIZE = 220
FROM = {"music": "Album art from YouTube Music", "video": "Video thumbnail, cropped to a square",
        "file": "Your own picture", "none": "No cover"}


class Editor:
    def __init__(self, window, song, on_save):
        self.window, self.song, self.on_save = window, song, on_save
        self.plugin = window.plugin
        api = self.plugin.api
        colors = api.colors()
        self.cover = {k: song.get(k) for k in ("cover", "cover_from", "cover_checked")}
        # What "Automatic" goes back to.
        self.automatic = dict(song.get("automatic_cover") or self.cover)
        self._loaded = queue.Queue()
        self._wanted = None

        win = self.win = api.open_window("Edit song", "620x360")
        win.resizable(False, False)
        win.transient(window.win.winfo_toplevel())
        win.bind("<Escape>", lambda e: self.close())
        win.bind("<Return>", lambda e: self.save())
        win.protocol("WM_DELETE_WINDOW", self.close)
        self.blank = ImageTk.PhotoImage(Image.new("RGB", (SIZE, SIZE), colors["TRACK_BG"]), master=win)

        bottom = ttk.Frame(win, padding=(20, 0, 20, 18))
        bottom.pack(side="bottom", fill="x")
        ttk.Button(bottom, text="Save", style="Accent.TButton", takefocus=0, command=self.save).pack(side="right")
        ttk.Button(bottom, text="Cancel", takefocus=0, command=self.close).pack(side="right", padx=8)

        left = ttk.Frame(win, padding=(20, 18, 0, 0))
        left.pack(side="left", anchor="n")
        self.picture = tk.Label(left, image=self.blank, borderwidth=0, bg=colors["BG"])
        self.picture.pack()
        self.source = ttk.Label(left, style="Muted.TLabel", wraplength=SIZE, justify="left")
        self.source.pack(anchor="w", pady=(6, 0))

        right = ttk.Frame(win, padding=(20, 16, 20, 0))
        right.pack(side="left", fill="both", expand=True)
        self.fields = {}
        for name, label in (("title", "TITLE"), ("artist", "ARTIST"), ("album", "ALBUM")):
            ttk.Label(right, text=label, style="Section.TLabel").pack(anchor="w")
            box = tk.Frame(right, bg=colors["PANEL"])
            box.pack(fill="x", pady=(2, 8))
            entry = tk.Entry(box, bg=colors["PANEL"], fg=colors["FG"], insertbackground=colors["FG"],
                             selectbackground=colors["TRACK_BG"], selectforeground=colors["FG"],
                             relief="flat", font=("Segoe UI", 10))
            entry.insert(0, song[name])
            entry.pack(fill="x", padx=8, pady=5)
            self.fields[name] = entry
        if song.get("video_title") and song["video_title"] != song["title"]:
            ttk.Label(right, text=f"Title on YouTube: {song['video_title']}", style="Muted.TLabel",
                      wraplength=330, justify="left").pack(anchor="w", pady=(0, 8))
        ttk.Label(right, text="COVER", style="Section.TLabel").pack(anchor="w", pady=(0, 3))
        buttons = ttk.Frame(right)
        buttons.pack(anchor="w")
        ttk.Button(buttons, text="Automatic", takefocus=0,
                   command=lambda: self._set_cover(**self.automatic)).pack(side="left")
        ttk.Button(buttons, text="Choose a picture…", takefocus=0,
                   command=self.choose_picture).pack(side="left", padx=6)
        ttk.Button(buttons, text="No cover", takefocus=0, command=lambda: self._set_cover(
            cover="", cover_from="none", cover_checked=True)).pack(side="left")

        self._show_cover()
        self.fields["title"].focus_set()
        self.fields["title"].selection_range(0, "end")
        self._poll()
        if not self.cover["cover_checked"]:
            self.plugin.find_cover(song, self._cover_found)

    # ------------------------------------------------------------ cover
    def _cover_found(self, song):
        """YouTube Music was searched for this song's album art."""
        if self.win is None:
            return
        self.automatic = {k: song.get(k) for k in self.cover}
        if not self.cover["cover_checked"]:
            self._set_cover(**self.automatic)

    def _set_cover(self, **cover):
        self.cover = cover
        self._show_cover()

    def _show_cover(self):
        url, checked = self.cover["cover"], self.cover["cover_checked"]
        self.source.configure(text=FROM[self.cover["cover_from"]] if checked else "Looking for the album art…")
        self._wanted = url
        self.picture.configure(image=self.blank)
        if url:
            threading.Thread(target=self._load, args=(url,), daemon=True, name="youtube-cover").start()

    def _load(self, url):
        try:
            image = lookup.load_cover(url, SIZE)
        except Exception:
            image = None
        self._loaded.put((url, image))

    def _poll(self):
        if self.win is None:
            return
        while not self._loaded.empty():
            url, image = self._loaded.get()
            if url != self._wanted:
                continue
            if image is None:
                self.source.configure(text="This cover can't be loaded.")
            else:
                self.photo = ImageTk.PhotoImage(image, master=self.win)
                self.picture.configure(image=self.photo)
        self.plugin.api.after(80, self._poll)

    def choose_picture(self):
        path = filedialog.askopenfilename(parent=self.win, title="Choose a cover", filetypes=[
            ("Pictures", "*.jpg *.jpeg *.png *.webp *.bmp *.gif"), ("All files", "*.*")])
        if not path:
            return
        try:
            lookup.load_cover(path, SIZE)
        except Exception:
            messagebox.showwarning("YouTube", "That file isn't a picture I can open.", parent=self.win)
            return
        self._set_cover(cover=path, cover_from="file", cover_checked=True)

    # ------------------------------------------------------------ window
    def save(self):
        values = {name: " ".join(entry.get().split()) for name, entry in self.fields.items()}
        for name in ("title", "artist"):
            if not values[name]:
                self.fields[name].focus_set()
                self.win.bell()
                return
        self.song.update(values, **self.cover, automatic_cover=self.automatic, edited=True)
        self.close()
        self.on_save(self.song)

    def close(self):
        if self.win is not None:
            win, self.win, self.window.editor = self.win, None, None
            win.destroy()
