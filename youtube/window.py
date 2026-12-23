"""The YouTube tool in the player's Tools panel: Find, Downloads and Followed. (Its settings are in the player's
Settings.)"""

import os
import queue
import subprocess
import time
import tkinter as tk
import webbrowser
from collections import Counter
from tkinter import ttk

from PIL import Image, ImageTk

from . import lookup
from .editor import Editor
from .follow import EVERY
from .listen import start_of
from .settings import ask_folder
from .titles import song_key

COVER = 44
PAGES = ("Find", "Downloads", "Followed", "Settings")
FIND, DOWNLOADS, FOLLOWED, SETTINGS = range(4)
STATUS = {"waiting": "Waiting", "busy": "Downloading…", "done": "Done", "failed": "Failed"}
# The two parts of a search: (row id, heading).
MUSIC, VIDEOS = ("#music", "SONGS ON YOUTUBE MUSIC"), ("#videos", "VIDEOS ON YOUTUBE")
CLOUD = ("#soundcloud", "ON SOUNDCLOUD")
WHERE = {"all": "Everywhere", "music": "YouTube Music", "youtube": "YouTube", "soundcloud": "SoundCloud"}
NO_PLAYLIST = "No playlist"
HAVE = {"same": "Already downloaded", "maybe": "You may have this", "album": "You have this"}
LISTEN = {"": "▶ Listen", "loading": "Getting it…", "playing": "■ Stop"}
HINT = "Paste a link to a song, playlist or album, or type what you're looking for."


def fmt_length(seconds):
    if not seconds:
        return "–"
    minutes, seconds = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02}:{seconds:02}" if hours else f"{minutes}:{seconds:02}"


def plural(n, word="song"):
    return f"{n} {word}{'' if n == 1 else 's'}"


def checked_text(when):
    """When a followed playlist was last looked at."""
    if not when:
        return "Not checked yet"
    ago = time.time() - when
    if ago < 90:
        return "Checked just now"
    if ago < 3600:
        return f"Checked {round(ago / 60)} min ago"
    if ago < 12 * 3600:
        return f"Checked {round(ago / 3600)} h ago"
    stamp = time.localtime(when)
    if time.strftime("%Y%m%d", stamp) == time.strftime("%Y%m%d"):
        return time.strftime("Checked today %H:%M", stamp)
    return f"Checked {stamp.tm_mday} " + time.strftime("%b %H:%M", stamp)


class YouTubeWindow:
    last_clipboard = None               # a copied link is only filled in once

    def __init__(self, plugin, host):
        self.plugin, self.host = plugin, host
        self.api = api = plugin.api
        colors = api.colors()
        self.results = queue.Queue()
        self.lookups = []               # what's being looked up now
        self._left_out = 0
        self._errors = []
        self._playlist = ""             # the name, if a playlist is shown
        self.covers = lookup.Covers(COVER)
        self.images = {}                # cover link -> PhotoImage
        self.editor = None
        self.songs = {}                 # row in Find (the video id) -> song
        self.ticked = set()             # rows in Find
        self.have = {}                  # row in Find -> ("same" or "maybe", path): see owned.py
        self._clicked = (None, False)   # the row of the last click, and if it was ticked
        self._kind = self._value = None
        self._whole = None              # the playlist the shown song is part of
        self._album = None              # an album of the library whose other songs are looked for: see find_album
        self._album_turn = 0
        self._note = ""                 # said before the status when the lookup is ready

        win = self.win = host.frame
        self.blank = ImageTk.PhotoImage(Image.new("RGB", (COVER, COVER), colors["TRACK_BG"]), master=win)
        ttk.Style().configure("YouTube.Treeview", rowheight=COVER + 8)

        # Find and Downloads, side by side as two buttons; the settings are in the player's Settings
        switch = ttk.Frame(win)
        switch.pack(fill="x")
        self.page_buttons = [ttk.Button(switch, text=name, style="Sort.Main.TButton", takefocus=0, cursor="hand2",
                                        command=lambda i=i: self.show_page(i)) for i, name in enumerate(PAGES[:SETTINGS])]
        for button in self.page_buttons:
            button.pack(side="left", padx=(0, 4))
        ttk.Button(switch, text="⚙  Settings  ›", style="Sort.Main.TButton", takefocus=0, cursor="hand2",
                   command=lambda: self.show_page(SETTINGS)).pack(side="right")
        holder = ttk.Frame(win, padding=(0, 12, 0, 0))
        holder.pack(fill="both", expand=True)
        self.pages = [ttk.Frame(holder) for _ in PAGES[:SETTINGS]]
        self._build_find(self.pages[FIND], colors)
        self._build_downloads(self.pages[DOWNLOADS])
        self._build_followed(self.pages[FOLLOWED])
        self.page = FIND
        self.refresh_downloads()
        self.refresh_followed()
        self._paste_link()
        self._focus_entry()
        self.plugin.owned.refresh(self.mark_owned)
        self._poll()

    # ------------------------------------------------------------ pages
    def show_page(self, index):
        if index == SETTINGS:           # (that's in the player's Settings)
            self.api.open_settings()
            return
        for page in self.pages:
            page.pack_forget()
        self.page = index
        self.pages[index].pack(fill="both", expand=True)
        for i, button in enumerate(self.page_buttons):
            button.configure(style="SortOn.Main.TButton" if i == index else "Sort.Main.TButton")
        if index == FOLLOWED:
            self.refresh_followed()

    @staticmethod
    def _table(parent, columns, selectmode):
        """A table with covers. columns: [(id, heading, width, stretch)], the first holds the cover."""
        frame = ttk.Frame(parent)
        frame.pack(fill="both", expand=True)
        tree = ttk.Treeview(frame, columns=[c[0] for c in columns[1:]], style="YouTube.Treeview",
                            selectmode=selectmode)
        bar = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        tree.pack(side="left", fill="both", expand=True)
        for i, (name, heading, width, stretch) in enumerate(columns):
            column = name if i else "#0"
            tree.heading(column, text=heading, anchor="w")
            tree.column(column, width=width, minwidth=min(width, 50), stretch=stretch, anchor="w")

        def fit(event):
            """The columns that can stretch share what's left of the width, so the table always fits the
            Tools panel."""
            fixed = sum(w for _n, _h, w, s in columns if not s)
            grow = [(n if i else "#0", w) for i, (n, _h, w, s) in enumerate(columns) if s]
            room, wanted = max(0, event.width - fixed - 2), sum(w for _c, w in grow)
            for column, width in grow:
                tree.column(column, width=max(50, room * width // max(1, wanted)))
        tree.bind("<Configure>", fit, add="+")
        return tree

    def _build_find(self, page, colors):
        top = ttk.Frame(page)
        top.pack(fill="x")
        ttk.Button(top, text="Find", style="Accent.TButton", takefocus=0,
                   command=self.find).pack(side="right", padx=(8, 0))
        self.where = ttk.Combobox(top, state="readonly", width=14, takefocus=0, values=list(WHERE.values()))
        self.where.current(list(WHERE).index(self.plugin.settings.get("find_where", "all")))
        self.where.bind("<<ComboboxSelected>>", lambda e: self._where_changed())
        self.where.pack(side="right", padx=(8, 0))
        box = tk.Frame(top, bg=colors["PANEL"])
        box.pack(side="left", fill="both", expand=True)
        self.entry = tk.Entry(box, bg=colors["PANEL"], fg=colors["FG"], insertbackground=colors["FG"],
                              selectbackground=colors["TRACK_BG"], selectforeground=colors["FG"],
                              relief="flat", font=("Segoe UI", 11))
        self.entry.pack(fill="both", expand=True, padx=10, pady=6)
        self.entry.bind("<Return>", lambda e: self.find())
        self.entry.bind("<Escape>", self._escape)

        line = ttk.Frame(page, padding=(0, 8, 0, 8))
        line.pack(fill="x")
        self.whole_button = ttk.Button(line, takefocus=0, command=self._find_whole)
        self.status = ttk.Label(line, text=HINT, style="Muted.TLabel")
        self.status.pack(side="left")

        # Packed before the table, so it stays visible in a small window.
        bottom = ttk.Frame(page, padding=(0, 12, 0, 0))
        bottom.pack(side="bottom", fill="x")
        self.add_button = ttk.Button(bottom, style="Accent.TButton", takefocus=0, command=self.add_ticked)
        self.add_button.pack(side="right")
        self.all_var = tk.BooleanVar(self.win, False)
        self.all_check = ttk.Checkbutton(bottom, text="Select all", variable=self.all_var, takefocus=0,
                                         command=self._tick_all)
        self.all_check.pack(side="left")
        self.hint = ttk.Label(bottom, text="Double-click a song to edit it.",
                              style="Muted.TLabel")
        self.hint.pack(side="left", padx=(18, 0))
        self.playlist_var = tk.BooleanVar(self.win, self.plugin.settings["make_playlist"])
        self.add_to = ttk.Frame(bottom)             # for songs that aren't a playlist
        ttk.Label(self.add_to, text="Also add to").pack(side="left", padx=(0, 6))
        self.add_to_box = ttk.Combobox(self.add_to, state="readonly", width=22, takefocus=0,
                                       postcommand=self._fill_add_to)
        self.add_to_box.set(NO_PLAYLIST)
        self.add_to_box.bind("<<ComboboxSelected>>", lambda e: self.add_to_box.selection_clear())
        self.add_to_box.pack(side="left")
        self.add_to.pack(side="left", padx=(18, 0))
        # Above that, only for a playlist or an album of the library:
        self.options = ttk.Frame(page, padding=(0, 10, 0, 0))
        self.playlist_check = ttk.Checkbutton(
            self.options, text="Also make it a playlist in the player", variable=self.playlist_var, takefocus=0,
            command=self._playlist_box_changed)
        self.follow_var = tk.BooleanVar(self.win, False)
        self.follow_check = ttk.Checkbutton(
            self.options, text="Follow this playlist: songs added to it later download by themselves",
            variable=self.follow_var, takefocus=0, command=self._update_ticks)
        self.into_var = tk.BooleanVar(self.win, True)
        self.into_check = ttk.Checkbutton(self.options, text="Into the same album folder", variable=self.into_var,
                                          takefocus=0)
        self._build_chapters(page, colors)
        self._build_listen_bar(page, colors)

        # (narrow, for the Tools panel: the columns that can, grow along when it's made wider)
        self.tree = self._table(page, [("song", "", 84, False), ("title", "TITLE", 180, True),
                                       ("artist", "ARTIST", 100, True), ("album", "ALBUM", 100, True), ("length", "LENGTH", 58, False),
                                       ("have", "IN YOUR LIBRARY", 125, False), ("listen", "", 84, False)],
                                "browse")
        self.tree.tag_configure("heading", font=("Segoe UI", 8, "bold"))
        self.tree.bind("<Button-1>", self._on_click)
        self.tree.bind("<Escape>", self._escape)
        self.tree.bind("<Double-Button-1>", self._on_double_click)
        self.tree.bind("<Button-3>", self._on_right_click)
        self.tree.bind("<space>", self._on_space)
        self.tree.bind("<Return>", lambda e: self.add_ticked())
        self.tree.bind("<Control-f>", lambda e: self._focus_entry())
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._show_chapters())
        self._update_ticks()

    # ------------------------------------------------------------ a long mix with chapters
    def _build_chapters(self, page, colors):
        """Under the results, for the song that's selected, if it has chapters: one song, or a song for each chapter."""
        self._chapters_of = None            # the song shown there
        self._chapter_turn = 0
        box = self.chapters = tk.Frame(page, bg=colors["PANEL"])
        inside = tk.Frame(box, bg=colors["PANEL"])
        inside.pack(fill="x", padx=12, pady=8)
        top = tk.Frame(inside, bg=colors["PANEL"])
        top.pack(fill="x")
        self.chapters_title = tk.Label(top, text="", bg=colors["PANEL"], fg=colors["FG"], font=("Segoe UI", 10, "bold"), anchor="w")
        self.chapters_title.pack(side="left")
        self.chapters_count = tk.Label(top, text="", bg=colors["PANEL"], fg="#e0a030", font=("Segoe UI", 10))
        self.chapters_count.pack(side="left", padx=(6, 0))
        self.split_var = tk.BooleanVar(self.win, True)
        for text, value in (("A song for each chapter", True), ("One song", False)):
            ttk.Radiobutton(top, text=text, variable=self.split_var, value=value, takefocus=0,
                            command=self._split_changed).pack(side="right", padx=(12, 0))
        self.chapter_list = ttk.Treeview(inside, columns=("n", "title", "length"), show="", height=4, selectmode="browse")
        for column, width, stretch in (("n", 34, False), ("title", 300, True), ("length", 60, False)):
            self.chapter_list.column(column, width=width, stretch=stretch, anchor="e" if column == "length" else "w")
        self.chapter_list.pack(fill="x", pady=(6, 0))
        self.chapter_list.bind("<Double-Button-1>", self._rename_chapter)
        tk.Label(inside, text="Into one album folder named after the mix, with the same cover. Double-click a name to change it.",
                 bg=colors["PANEL"], fg=colors["MUTED"], font=("Segoe UI", 9), anchor="w").pack(fill="x", pady=(4, 0))

    def _show_chapters(self):
        """The selected song: its chapters, looked up first if it's long and they aren't known yet."""
        rows = [r for r in self.tree.selection() if r in self.songs]
        song = self.songs[rows[0]] if rows else None
        if song is not None and "chapters" not in song and (song["length"] or 0) >= lookup.LONG:
            self._chapter_turn += 1
            turn, wanted = self._chapter_turn, song
            song["chapters"] = None         # (being looked up)
            self.status.configure(text="Looking for chapters in this mix…")

            def found(result, error):
                if self.win is None:
                    return
                wanted["chapters"] = result or []
                if turn == self._chapter_turn and self.status.cget("text").startswith("Looking for chapters"):
                    self.status.configure(text=f"{plural(len(result), 'chapter')} in this mix." if result else "This mix has no chapters.")
                self._show_chapters()
            self.api.run_in_background(lambda: lookup.find_chapters(wanted), found)
        if not song or not song.get("chapters"):
            self._chapters_of = None
            self.chapters.pack_forget()
            return
        self._chapters_of = song
        song.setdefault("split", True)
        self.split_var.set(song["split"])
        self.chapters_title.configure(text=f"{song['title'][:60]} · {fmt_length(song['length'])} ·")
        self.chapters_count.configure(text=plural(len(song["chapters"]), "chapter"))
        names = song.get("chapter_titles") or [c["title"] for c in song["chapters"]]
        self.chapter_list.delete(*self.chapter_list.get_children())
        for n, (part, name) in enumerate(zip(song["chapters"], names), 1):
            self.chapter_list.insert("", "end", iid=str(n - 1), values=(n, name, fmt_length(part["end"] - part["start"])))
        self.chapter_list.configure(height=min(5, len(song["chapters"])))
        self.chapters.pack(side="bottom", fill="x", pady=(10, 0), before=self.tree.master)

    def _split_changed(self):
        if self._chapters_of is not None:
            self._chapters_of["split"] = bool(self.split_var.get())

    def _rename_chapter(self, event):
        row, song = self.chapter_list.identify_row(event.y), self._chapters_of
        if not row or song is None:
            return
        x, y, width, height = self.chapter_list.bbox(row, "title")
        entry = ttk.Entry(self.chapter_list)
        entry.insert(0, self.chapter_list.set(row, "title"))
        entry.select_range(0, "end")
        entry.place(x=x, y=y, width=width, height=height)
        entry.focus_set()

        def done(keep):
            name = entry.get().strip()
            entry.destroy()
            if keep and name:
                names = song.get("chapter_titles") or [c["title"] for c in song["chapters"]]
                names[int(row)] = name
                song["chapter_titles"] = names
                self.chapter_list.set(row, "title", name)
        entry.bind("<Return>", lambda e: done(True))
        entry.bind("<FocusOut>", lambda e: done(True))
        entry.bind("<Escape>", lambda e: done(False))

    def _where_changed(self):
        self.where.selection_clear()
        self.plugin.change(find_where=list(WHERE)[self.where.current()])
        if self._kind == "search":
            self.find()

    def _build_listen_bar(self, page, colors):
        """Listening: the song, a bar with how far it is, and Stop. Only there while something plays."""
        bar = self.listen_bar = tk.Frame(page, bg=colors["TRACK_BG"])
        inside = tk.Frame(bar, bg=colors["TRACK_BG"])
        inside.pack(fill="x", padx=12, pady=8)
        tk.Label(inside, text="▶", bg=colors["TRACK_BG"], fg=colors["ACCENT"], font=("Segoe UI", 10)).pack(side="left")
        ttk.Button(inside, text="■  Stop", takefocus=0, command=self.stop_listening).pack(side="right", padx=(12, 0))
        self.listen_time = tk.Label(inside, text="", bg=colors["TRACK_BG"], fg=colors["MUTED"], font=("Segoe UI", 9))
        self.listen_time.pack(side="right", padx=(10, 0))
        self.listen_line = tk.Canvas(inside, width=90, height=4, bg=colors["PANEL"], highlightthickness=0)
        self.listen_line.pack(side="right", padx=(12, 0))
        self.listen_done = self.listen_line.create_rectangle(0, 0, 0, 4, width=0, fill=colors["ACCENT"])
        self.listen_text = tk.Label(inside, text="", bg=colors["TRACK_BG"], fg=colors["FG"], anchor="w",
                                    font=("Segoe UI", 9))
        self.listen_text.pack(side="left", fill="x", expand=True, padx=(8, 0))

    def _fill_add_to(self):
        self.add_to_box.configure(values=[NO_PLAYLIST, *self.api.playlists()])

    def _chosen_playlist(self):
        """The player's playlist that single songs are added to, or ""."""
        name = self.add_to_box.get()
        return name if name in self.api.playlists() else ""

    def _build_downloads(self, page):
        self.downloads_label = ttk.Label(page, text="", style="Muted.TLabel", padding=(0, 0, 0, 8))
        self.downloads_label.pack(anchor="w")
        bottom = ttk.Frame(page, padding=(0, 12, 0, 0))
        bottom.pack(side="bottom", fill="x")
        ttk.Button(bottom, text="Remove selected", takefocus=0,
                   command=self.remove_selected).pack(side="left")
        ttk.Button(bottom, text="Clear finished", takefocus=0,
                   command=self.clear_finished).pack(side="left", padx=8)
        self.retry_button = ttk.Button(bottom, text="Try again", style="Accent.TButton", takefocus=0,
                                       command=self.retry)
        self.retry_button.pack(side="right")
        self.down_tree = self._table(page, [("song", "", 64, False), ("title", "TITLE", 200, True),
                                            ("artist", "ARTIST", 110, True), ("status", "STATUS", 220, True)],
                                     "extended")
        self.down_tree.bind("<Double-Button-1>", lambda e: self.edit(self.down_tree.identify_row(e.y)))
        self.down_tree.bind("<Button-3>", self._on_right_click)
        self.down_tree.bind("<Delete>", lambda e: self.remove_selected())

    def _build_followed(self, page):
        self.followed_label = ttk.Label(page, style="Muted.TLabel", padding=(0, 0, 0, 8), justify="left")
        self.followed_label.pack(anchor="w", fill="x")
        self.followed_label.bind("<Configure>", lambda e: self.followed_label.configure(wraplength=max(200, e.width)))
        bottom = ttk.Frame(page, padding=(0, 12, 0, 0))
        bottom.pack(side="bottom", fill="x")
        self.stop_follow_button = ttk.Button(bottom, text="Stop following", takefocus=0, command=self.stop_following)
        self.stop_follow_button.pack(side="left")
        self.check_button = ttk.Button(bottom, text="Check now", style="Accent.TButton", takefocus=0,
                                       command=self.check_now)
        self.check_button.pack(side="right")
        self.follow_tree = self._table(page, [("list", "", 64, False), ("name", "PLAYLIST", 190, True),
                                              ("about", "", 170, True), ("looked", "LOOKED", 150, True),
                                              ("new", "NEW", 70, False)], "extended")
        self.follow_tree.bind("<Double-Button-1>", self._show_followed)
        self.follow_tree.bind("<Delete>", lambda e: self.stop_following())
        self.follow_tree.bind("<<TreeviewSelect>>", lambda e: self._followed_buttons())

    # ------------------------------------------------------------ followed playlists
    def refresh_followed(self):
        if self.win is None:
            return
        followed, tree = self.plugin.followed, self.follow_tree
        lists = followed.lists
        wanted = {entry["id"] for entry in lists}
        tree.delete(*[row for row in tree.get_children() if row not in wanted])
        busy = {followed.checking, *followed._waiting}
        for i, entry in enumerate(lists):
            into = entry.get("app_playlist")
            about = f"{plural(entry.get('count', 0))} · " + (f"into “{into}”" if into else "no playlist")
            looked = "Checking…" if entry["id"] in busy else (
                f"Didn't work: {entry['error']}" if entry.get("error") else checked_text(entry.get("checked")))
            values = (entry["name"], about, looked, f"{entry['new']} new" if entry.get("new") else "")
            image = self.images.get(entry.get("cover"), self.blank)
            if tree.exists(entry["id"]):
                tree.item(entry["id"], values=values, image=image)
            else:
                tree.insert("", i, iid=entry["id"], values=values, image=image)
        self.followed_label.configure(text=(
            f"Followed YouTube playlists are checked every {EVERY // 3600} hours while the player runs. "
            "New songs download by themselves." if lists else
            "You don't follow a playlist yet. Look one up in Find and tick “Follow this playlist”: songs that "
            "are added to it on YouTube later download by themselves."))
        self.page_buttons[FOLLOWED].configure(text="Followed" + (f"  ({len(lists)})" if lists else ""))
        self._followed_buttons()
        if self.page == FOLLOWED and self.host.shown:
            followed.seen()             # (the marks stay on screen until the page is shown again)

    def _followed_buttons(self):
        lists = self.plugin.followed.lists
        self.stop_follow_button.state(["!disabled" if self.follow_tree.selection() else "disabled"])
        self.check_button.state(["!disabled" if lists else "disabled"])
        self.check_button.configure(text="Check now" if len(self.follow_tree.selection()) != 1 else "Check this one")

    def stop_following(self):
        chosen = set(self.follow_tree.selection())
        if chosen:
            self.plugin.followed.stop(chosen)
            if self._playlist and self.songs and next(iter(self.songs.values())).get("list_id") in chosen:
                self.follow_var.set(False)

    def check_now(self):
        if not self.plugin.folder and not ask_folder(self.plugin, self.win):
            return
        self.plugin.followed.check(list(self.follow_tree.selection()) or None)

    def _show_followed(self, event):
        entry = self.plugin.followed.get(self.follow_tree.identify_row(event.y))
        if entry is not None:
            self.entry.delete(0, "end")
            self.entry.insert(0, entry["url"])
            self.show_page(FIND)
            self.find()

    # ------------------------------------------------------------ find
    def _focus_entry(self):
        self.show_page(FIND)
        self.entry.focus_set()
        self.entry.selection_range(0, "end")
        return "break"

    def _paste_link(self):
        """Fill in a YouTube link that was just copied."""
        try:
            text = self.win.clipboard_get().strip()
        except tk.TclError:             # empty, or a picture
            return False
        if text == YouTubeWindow.last_clipboard or not lookup.is_youtube_link(text):
            return False
        YouTubeWindow.last_clipboard = text
        self.entry.delete(0, "end")
        self.entry.insert(0, text)
        self.status.configure(text="The link you copied is filled in. Press Enter to look it up.")
        return True

    def find(self):
        if self.plugin.updating:
            self.status.configure(text="yt-dlp is being updated. Try again in a moment.")
            return
        kind, value, whole = lookup.parse(self.entry.get())
        if kind is None:
            self.status.configure(text=HINT)
        elif kind == "other":
            self.status.configure(text="That link isn't a song or playlist on YouTube or SoundCloud.")
        else:
            self._start(kind, value, whole)

    def _find_whole(self):
        self._start("playlist", self._whole, None)

    def find_text(self, text):
        """Right-click a song › Find on YouTube…"""
        self.show_page(FIND)
        self.entry.delete(0, "end")
        self.entry.insert(0, text)
        self.find()

    def find_album(self, songs):
        """Right-click an album › Find the rest on YouTube…: the album on YouTube Music, with the songs you
        don't have yet ticked. songs: those of the library (dicts from api.song)."""
        self.show_page(FIND)
        name = songs[0]["album"]
        artist = Counter(s["album_artist"] or s["artist"] for s in songs).most_common(1)[0][0]
        folders = {os.path.dirname(s["path"]) for s in songs}
        album = {"name": name, "artist": artist, "folder": folders.pop() if len(folders) == 1 else "",
                 "titles": {song_key(s["title"]): s["path"] for s in songs}}
        self.entry.delete(0, "end")
        self.entry.insert(0, name)
        if self.plugin.updating:
            self.status.configure(text="yt-dlp is being updated. Try again in a moment.")
            return
        self._start(None, "", None)     # (empties the list)
        self._album_turn += 1
        turn = self._album_turn
        self.status.configure(text=f"Looking for “{name}” on YouTube Music…")

        def found(url, error):
            if self.win is None or turn != self._album_turn:
                return
            if url:
                self._start("playlist", url, None, album=album)
            else:
                self._start("search", f"{artist} {name}".strip(), None, album=album)
                self._note = ("YouTube Music didn't answer. " if error else
                              "This album isn't on YouTube Music. ") + "Songs and videos for it: "
        self.api.run_in_background(lambda: lookup.find_album(name, artist), found)

    def _start(self, kind, value, whole, album=None):
        self._album_turn += 1           # (an album that's still being looked for isn't wanted anymore)
        self.stop_listening()
        self._album, self._note = album, ""
        for running in self.lookups:
            running.cancel()
        self._left_out, self._errors = 0, []
        self.tree.delete(*self.tree.get_children())
        self.songs.clear()
        self.ticked.clear()
        self.have.clear()
        self.plugin.owned.refresh(self.mark_owned)
        self._kind, self._value, self._whole = kind, value, whole
        self._playlist = ""
        self.whole_button.pack_forget()
        self._show_options()
        self.hint.pack(side="left", padx=(18, 0))
        self.add_to.pack(side="left", padx=(18, 0))
        self._update_ticks()
        if kind is None:
            self.lookups = []
            return
        self.status.configure(text="Searching…" if kind == "search" else "Looking up the link…")
        self.chapters.pack_forget()
        self._chapters_of = None
        if kind != "search":
            self.lookups = [lookup.Lookup(kind, value, self.results)]
            return
        where = self.plugin.settings.get("find_where", "all")
        self.lookups = []
        if where in ("all", "youtube"):
            self.lookups.append(lookup.Lookup(kind, value, self.results))
        if where in ("all", "music"):
            self.lookups.append(lookup.MusicSearch(value, self.results))
        if where in ("all", "soundcloud"):
            self.lookups.append(lookup.Lookup(kind, value, self.results, site="soundcloud"))

    def _add_row(self, song):
        row, searching = song["id"], self._kind == "search"
        self.plugin.tidy(song)
        known = self.songs.get(row)
        if known is not None:
            if not searching or known["music"] or not song["music"]:
                return                  # twice in the playlist, or already among the real songs
            self.tree.delete(row)       # was found as a video first: move it up
            del self.songs[row]
        self.songs[row] = song
        self._look_up_owned(song)
        if not searching and row not in self.have:
            self.ticked.add(row)        # you asked for these; a search is for choosing
        place = "end"
        if searching:
            cloud = song.get("site") == "soundcloud"
            heading, text = CLOUD if cloud else MUSIC if song["music"] else VIDEOS
            if not self.tree.exists(heading):
                at = 0 if song["music"] else self.tree.index(CLOUD[0]) if not cloud and self.tree.exists(CLOUD[0]) else "end"
                self.tree.insert("", at, iid=heading, values=(text,), tags="heading")
            if song["music"]:
                place = sum(s["music"] for s in self.songs.values())    # below the heading and the others
            elif not cloud and self.tree.exists(CLOUD[0]):              # videos stay above SoundCloud
                place = self.tree.index(CLOUD[0])
        self.tree.insert("", place, iid=row, image=self._image(song),
                         values=self._values(song))
        self._show_tick(row)

    def _found_all(self, source, error):
        """One lookup is ready (a search has two)."""
        self.lookups.remove(source)
        self._left_out += source.left_out
        if error:
            self._errors.append(error)
            self.api.log(f"{type(source).__name__}: {error}")
        count = len(self.songs)
        if self._kind == "search":          # videos of songs that were found too get their album art
            found = [s for s in self.songs.values() if s["music"]]
            for song in self.songs.values():
                match = None if song["cover_checked"] else lookup.best_match(song, found)
                if match is not None:
                    self.plugin.use_cover(song, match)
                    self.tree.item(song["id"], image=self._image(song))
        elif self._kind == "video":
            for song in self.songs.values():
                if not song["cover_checked"]:
                    self.plugin.find_cover(song)
        elif self._kind == "playlist" and count:
            self._found_list()
        if self.lookups:
            if count:
                self.status.configure(text=f"{plural(count, 'result')}. Still searching…")
            return
        if self._kind == "search" and not self.tree.exists(MUSIC[0]) and count:
            why = "YouTube Music didn't answer" if self._errors else "Nothing on YouTube Music"
            text = f"{why}, but {plural(count, 'video')} on YouTube. Tick the ones you want."
        elif not count:
            text = self._errors[0] if self._errors else "Nothing found."
        elif self._kind == "search":
            text = f"{plural(count, 'result')}. Tick the songs you want."
        elif self._kind == "video":
            text = "Found it."
        elif lookup.is_mix(self._value):
            text = f"The first {count} songs of the mix (mixes never end)."
        else:
            name = next(iter(self.songs.values()))["list"]
            text = (f"“{name[:50]}”: " if name else "") + plural(count) + "."
        have = len(self.have)
        if have and count == 1 and self._album is None:
            text = ("You already downloaded this song." if "same" in self.have[next(iter(self.songs))]
                    else "Found it, but you may already have this song.")
        elif have and self._kind != "search":
            text += f" You already have {have if have < count else 'all'} of them."
        if self._left_out:
            text += f" {plural(self._left_out, 'private or deleted video')} left out."
        if self._album is not None and count and self._kind == "playlist":
            have = sum(row in self.have for row in self.songs)
            text = f"Album on YouTube Music · {plural(count)} · " + (
                "you have all of them." if have >= count else
                f"you have {have}: the other {count - have} are ticked." if have else "none of them in your library.")
        self.status.configure(text=self._note + text)
        if self._whole:
            self.whole_button.configure(text=f"Show the first {lookup.MIX_SONGS} of the mix"
                                        if lookup.is_mix(self._whole) else "Show the whole playlist")
            self.whole_button.pack(side="right")

    def _found_list(self):
        """A playlist, an album, or something else with songs (a mix, a channel)."""
        songs = list(self.songs.values())
        name, list_id = songs[0]["list"], songs[0]["list_id"]
        if list_id.startswith("OLAK5uy"):
            artist = Counter(s["artist"] for s in songs).most_common(1)[0][0]
            for song in songs:
                song["album_artist"] = artist
            if self._album is not None:
                self.add_to.pack_forget()       # (they go with the album)
                self._show_options()
        elif name and not list_id.startswith("UC") and not lookup.is_mix(self._value):
            self._playlist = name
            for song in songs:
                song.update(playlist=name, number=song["index"], count=max(song["list_count"], len(songs)))
            self.hint.pack_forget()           # no room for all of them
            self.add_to.pack_forget()
            self.follow_var.set(self.plugin.followed.get(list_id) is not None)
            self._show_options()
            self._update_ticks()

    def _show_options(self):
        """The ticks above the bottom line: for a playlist, or for an album of the library."""
        for check in (self.playlist_check, self.follow_check, self.into_check):
            check.pack_forget()
        self.options.pack_forget()
        if self._playlist:
            self.playlist_check.pack(anchor="w")
            self.follow_check.pack(anchor="w", pady=(4, 0))
        elif self._album is not None and self._album["folder"] and self._kind == "playlist":
            self.into_check.pack(anchor="w")
        else:
            return
        self.options.pack(side="bottom", fill="x", before=self.tree.master)

    # ------------------------------------------------------------ ticks
    def _on_click(self, event):
        row = self.tree.identify_row(event.y)
        if row in self.songs and self.tree.identify_column(event.x) == "#6":
            self.listen(row)
            return "break"
        if row in self.songs and self.tree.identify_region(event.x, event.y) in ("tree", "cell"):
            self._clicked = row, row in self.ticked
            self._toggle(row)

    def _on_double_click(self, event):
        row = self.tree.identify_row(event.y)
        if row in self.songs and self.tree.identify_column(event.x) == "#6":
            return "break"
        if row in self.songs:
            if self._clicked[0] == row:
                self._tick([row], self._clicked[1])         # undo the first click
            self.edit(row)

    def _toggle(self, row):
        kind, path = self.have.get(row, (None, None))
        if row not in self.ticked and kind == "same" and path in self.api.library():
            self.status.configure(text=f"“{self.songs[row]['title'][:60]}” is already downloaded. "
                                       "Right-click it to play it.")
            return
        self._tick([row], row not in self.ticked)

    def _tick_all(self):
        """Everything you don't have yet; or nothing."""
        on = self.all_var.get()
        self._tick([row for row in self.songs if not on or row not in self.have], on)

    # ------------------------------------------------------------ songs you have
    def _look_up_owned(self, song):
        if self._album is not None:     # a song of the album that's being completed
            path = self._album["titles"].get(song_key(song["title"]))
            if path is not None:
                self.have[song["id"]] = ("album", path)
                return
        found = self.plugin.owned.find(song)
        if found is None:
            self.have.pop(song["id"], None)
        else:
            self.have[song["id"]] = found

    def mark_owned(self):
        """Look again which of the shown songs are in the library: that just became known,
        or a song was downloaded."""
        if self.win is None:
            return
        for row, song in self.songs.items():
            before = self.have.get(row)
            self._look_up_owned(song)
            if self.have.get(row) != before:
                self.tree.item(row, values=self._values(song))
                if row in self.have:
                    self.ticked.discard(row)
                    self._show_tick(row)
        self._update_ticks()

    def _playlist_box_changed(self):
        self.plugin.change(make_playlist=self.playlist_var.get())
        self._update_ticks()

    def _on_right_click(self, event):
        tree = event.widget
        row = tree.identify_row(event.y)
        song = self._shown_song(row)
        if song is None:
            return
        if row not in tree.selection():
            tree.selection_set(row)
        colors = self.api.colors()
        menu = tk.Menu(self.win, tearoff=0, bg=colors["PANEL"], fg=colors["FG"], borderwidth=0,
                       activebackground=colors["ACCENT"], activeforeground=colors["ON_ACCENT"])
        menu.add_command(label="Edit details and cover…", command=lambda: self.edit(row),
                         state="normal" if self._can_edit(song) else "disabled")
        menu.add_command(label="Open on YouTube", command=lambda: webbrowser.open(
            f"https://www.youtube.com/watch?v={song['id']}"))
        if song.get("status") == "failed":
            menu.add_command(label="Try again", command=lambda: self.plugin.retry({song["id"]}))
        have = self.plugin.owned.find(song)
        if have is not None:
            menu.add_separator()
            menu.add_command(label="Play the one you have", command=lambda: self.api.play(have[1]))
            menu.add_command(label="Show the one you have in Explorer", command=lambda: subprocess.Popen(
                f'explorer /select,"{have[1]}"'))
        menu.tk_popup(event.x_root, event.y_root)

    def _shown_song(self, row):
        """The song of a row on the page that's open, or None."""
        if self.page == DOWNLOADS:
            return next((s for s in self.plugin.downloads if s["id"] == row), None)
        return self.songs.get(row)

    @staticmethod
    def _can_edit(song):
        return song.get("status", "waiting") in ("waiting", "failed")

    def edit(self, row):
        song = self._shown_song(row)
        if song is None or not self._can_edit(song):
            return
        if self.editor is not None:
            self.editor.close()
        self.editor = Editor(self, song, self.refresh_song)

    def refresh_song(self, song):
        """This song's details or cover changed."""
        if self.songs.get(song["id"]) is song:
            self._look_up_owned(song)           # other names may be another song
            self.tree.item(song["id"], image=self._image(song), values=self._values(song))
        self.refresh_downloads()
        self.plugin.queue_changed()

    def _values(self, song):
        listener = self.plugin.listener
        listening = listener.state if listener.song is not None and listener.song["id"] == song["id"] else ""
        return (song["title"], song["artist"], song["album"], fmt_length(song["length"]),
                HAVE[self.have[song["id"]][0]] if song["id"] in self.have else "", LISTEN[listening])

    def _image(self, song):
        return self.images.get(song["cover"], self.blank)

    def _on_space(self, event):
        for row in self.songs.keys() & set(self.tree.selection()):
            self._toggle(row)
        return "break"

    def _tick(self, rows, on):
        for row in list(rows):
            (self.ticked.add if on else self.ticked.discard)(row)
            self._show_tick(row)
        self._update_ticks()

    def _show_tick(self, row):
        self.tree.item(row, text="   ☑" if row in self.ticked else "   ☐")

    def _update_ticks(self):
        n, missing = len(self.ticked), sum(row not in self.have for row in self.songs)
        text = f"Download {plural(n)}" if n else "Make the playlist" if self._from_library() else \
            "Follow this playlist" if self._follow_changes() and self.follow_var.get() else \
            "Stop following" if self._follow_changes() else "Download"
        self.add_button.configure(text=text)
        self.add_button.state(["disabled" if text == "Download" else "!disabled"])
        self.all_check.state(["!disabled" if missing or n else "disabled"])
        self.all_var.set(bool(n) and n >= missing)

    def _from_library(self):
        """[(number, path)]: songs of the shown playlist that don't need downloading."""
        if not self._playlist or not self.playlist_var.get():
            return []
        return [(self.songs[row]["number"], path) for row, (_kind, path) in self.have.items()
                if row not in self.ticked]

    def _follow_changes(self):
        """Is "Follow this playlist" ticked for the shown playlist while it isn't followed, or the other way?"""
        if not self._playlist or not self.songs:
            return False
        followed = self.plugin.followed.get(next(iter(self.songs.values()))["list_id"]) is not None
        return self.follow_var.get() != followed

    def add_ticked(self):
        chosen = [song for row, song in self.songs.items() if row in self.ticked]
        ready = self._from_library()
        following = self._follow_changes()
        if not chosen and not ready and not following:
            return
        if (chosen or following and self.follow_var.get()) and not self.plugin.folder \
                and not ask_folder(self.plugin, self.win):      # the first time
            self.status.configure(text="Choose a download folder first.")
            return
        text = ""
        if following:
            first = next(iter(self.songs.values()))
            if self.follow_var.get():
                self.plugin.followed.follow(self._value, first["list_id"], self._playlist, list(self.songs.values()),
                                            self._playlist if self.playlist_var.get() else "")
                text = "Followed: new songs download by themselves. "
            else:
                self.plugin.followed.stop({first["list_id"]})
                text = "Not followed anymore. "
        if self._album is not None:
            album = self._album
            for song in chosen:     # they join the album of the library
                song.update(album=album["name"], album_artist=album["artist"], joins=True, single=False)
                if album["folder"] and self.into_var.get() and self._kind == "playlist":
                    song["into"] = album["folder"]
        if ready:
            self.plugin.place(self._playlist, ready)
            text = f"{plural(len(ready))} you already have {'is' if len(ready) == 1 else 'are'} in the playlist. "
        for song in chosen:
            if self._playlist:
                song["app_playlist"] = self._playlist if self.playlist_var.get() else ""
            elif self._album is not None and self._kind == "playlist":
                song["app_playlist"] = ""
            else:
                song["app_playlist"] = self._chosen_playlist()
        new = self.plugin.add_downloads(chosen) if chosen else 0
        self._tick(self.songs, False)
        known = len(chosen) - new
        if new:
            text += f"{plural(new)} added to Downloads. "
        if known:
            text += f"{plural(known)} {'was' if known == 1 else 'were'} already on the list."
        self.status.configure(text=text.strip())
        self._update_ticks()

    # ------------------------------------------------------------ listen first
    def listen(self, row):
        """▶ Listen, or ■ Stop if that one is on."""
        listener = self.plugin.listener
        if listener.song is not None and listener.song["id"] == row:
            self.stop_listening()
        elif row in self.songs:
            listener.start(self.songs[row])

    def stop_listening(self):
        self.plugin.listener.stop()

    def _escape(self, event):
        if self.plugin.listener.state:
            self.stop_listening()
            return "break"
        return None

    def listen_changed(self):
        """The listener started, stopped or is playing now."""
        if self.win is None:
            return
        for row, song in self.songs.items():
            if self.tree.exists(row):
                self.tree.item(row, values=self._values(song))
        listener = self.plugin.listener
        if listener.state:
            song = listener.song
            begin = start_of(song.get("length"))
            what = "Getting a piece of" if listener.state == "loading" else "Listening:"
            self.listen_text.configure(text=f"{what} {song['title']}" + (f" — {song['artist']}" if song["artist"] else "")
                                       + (f", from {fmt_length(begin)}" if begin else ""))
            if not self.listen_bar.winfo_manager():
                self.listen_bar.pack(fill="x", pady=(0, 8), before=self.tree.master)
            self._listen_progress()
        else:
            self.listen_bar.pack_forget()
            if listener.error:
                self.status.configure(text=f"Can't listen to it: {listener.error}")
                listener.error = ""

    def _listen_progress(self):
        listener = self.plugin.listener
        at, length = listener.position(), listener.length
        width = int(self.listen_line.cget("width"))
        self.listen_line.coords(self.listen_done, 0, 0, width * at / max(1, length), 4)
        self.listen_time.configure(text=f"{fmt_length(at) if at >= 1 else '0:00'} / {fmt_length(length)}"
                                   if listener.state == "playing" else "")

    # ------------------------------------------------------------ downloads
    def refresh_downloads(self):
        tree, songs = self.down_tree, self.plugin.downloads
        wanted = {s["id"] for s in songs}
        tree.delete(*[row for row in tree.get_children() if row not in wanted])
        for i, song in enumerate(songs):
            values = (song["title"], song["artist"], self._status_text(song))
            if tree.exists(song["id"]):
                tree.item(song["id"], values=values, image=self._image(song))
            else:
                tree.insert("", i, iid=song["id"], values=values,
                            image=self._image(song))
        self._show_counts()

    @staticmethod
    def _status_text(song):
        detail = song.get("detail")
        if song["status"] == "failed" and detail:
            return f"Failed: {detail}"
        return detail if song["status"] in ("busy", "done") and detail else STATUS[song["status"]]

    def update_status(self, song):
        """Progress of one song: cheaper than refresh_downloads()."""
        if self.down_tree.exists(song["id"]):
            self.down_tree.item(song["id"], values=(song["title"], song["artist"], self._status_text(song)))
            self._show_counts()

    def _show_counts(self):
        songs = self.plugin.downloads
        counts = {key: sum(s["status"] == key for s in songs) for key in STATUS}
        self.downloads_label.configure(
            text="  ·  ".join(f"{n} {STATUS[key].rstrip('…').lower()}" for key, n in counts.items() if n)
            or "Nothing here yet. Songs you pick in Find show up here.")
        paused = self.plugin.downloader.paused
        if paused and counts["waiting"]:
            self.downloads_label.configure(text=f"Paused: {paused}")
        self.retry_button.configure(text="Go on" if paused and counts["waiting"] and not counts["failed"]
                                    else "Try again")
        self.retry_button.state(["!disabled" if counts["failed"] or paused and counts["waiting"] else "disabled"])
        to_do = counts["waiting"] + counts["busy"]
        self.page_buttons[1].configure(text="Downloads" + (f"  ({to_do})" if to_do else ""))

    def remove_selected(self):
        """Also stops the ones that are being downloaded."""
        self.plugin.remove_downloads(set(self.down_tree.selection()))
        self.refresh_downloads()

    def retry(self):
        """The selected songs that failed, or else all of them."""
        failed = {s["id"] for s in self.plugin.downloads if s["status"] == "failed"}
        self.plugin.retry(failed & set(self.down_tree.selection()) or None)

    def clear_finished(self):
        self.plugin.remove_downloads({s["id"] for s in self.plugin.downloads if s["status"] == "done"})
        self.refresh_downloads()

    # ------------------------------------------------------------ background results
    def _poll(self):
        if self.win is None:
            return
        added = False
        while True:
            try:
                what, source, value = self.results.get_nowait()
            except queue.Empty:
                break
            if source not in self.lookups:
                continue                # from a search that was replaced
            if what == "song":
                self._add_row(value)
                added = True
            else:
                self._found_all(source, value)
        if added:
            self._update_ticks()
        if self.plugin.listener.state == "playing":
            self._listen_progress()
        self._load_covers()
        self.api.after(100, self._poll)

    def _load_covers(self):
        tree = (self.tree, self.down_tree, self.follow_tree)[self.page]
        songs = ({s["id"]: s for s in self.plugin.downloads} if self.page == DOWNLOADS else
                 {e["id"]: e for e in self.plugin.followed.lists} if self.page == FOLLOWED else self.songs)
        rows = tree.get_children()
        first, last = tree.yview()
        for row in reversed(rows[int(first * len(rows)):int(last * len(rows)) + 1]):
            url = songs[row].get("cover", "") if row in songs else ""
            if url and url not in self.images:
                self.covers.want(url)
        while True:
            try:
                url, image = self.covers.results.get_nowait()
            except queue.Empty:
                return
            self.images[url] = photo = ImageTk.PhotoImage(image, master=self.win)
            for tree, songs in ((self.tree, self.songs.values()), (self.down_tree, self.plugin.downloads),
                                (self.follow_tree, self.plugin.followed.lists)):
                for song in songs:
                    if song.get("cover") == url and tree.exists(song["id"]):
                        tree.item(song["id"], image=photo)

    # ------------------------------------------------------------ in the Tools panel
    def shown(self):
        """The panel shows this tool (again): a link that was copied meanwhile is filled in."""
        if self._paste_link() or self.page == FIND:
            self._focus_entry()
        elif self.page == FOLLOWED:
            self.refresh_followed()

    def hidden(self):
        """The panel was closed, or another tool is shown: what plays to listen to stops."""
        self.stop_listening()

    def lift(self):
        self.host.show()

    def closed(self):
        """Taken away: the plugin is turned off."""
        self.close()

    def close(self):
        if self.win is None:
            return
        self.plugin.listener.stop(tell=False)
        win, self.win, self.plugin.window = self.win, None, None
        for running in self.lookups:
            running.cancel()
        if self.editor is not None:
            self.editor.close()
        self.covers.close()
        win.destroy()
