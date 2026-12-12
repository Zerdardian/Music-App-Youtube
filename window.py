"""The YouTube window: like Settings, with the pages in a sidebar on the left."""

import os
import queue
import subprocess
import tkinter as tk
import webbrowser
from collections import Counter
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageTk

from . import layout, lookup, updates
from .editor import Editor

COVER = 44
PAGES = ("Find", "Downloads", "Settings")
STATUS = {"waiting": "Waiting", "busy": "Downloading…", "done": "Done", "failed": "Failed"}
# The two parts of a search: (row id, heading).
MUSIC, VIDEOS = ("#music", "SONGS ON YOUTUBE MUSIC"), ("#videos", "VIDEOS ON YOUTUBE")
NO_PLAYLIST = "No playlist"
HAVE = {"same": "Already downloaded", "maybe": "You may have this"}
HINT = "Paste a link to a song, playlist or album, or type what you're looking for."


def fmt_length(seconds):
    if not seconds:
        return "–"
    minutes, seconds = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02}:{seconds:02}" if hours else f"{minutes}:{seconds:02}"


def plural(n, word="song"):
    return f"{n} {word}{'' if n == 1 else 's'}"


class YouTubeWindow:
    last_clipboard = None               # a copied link is only filled in once

    def __init__(self, plugin):
        self.plugin = plugin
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

        win = self.win = api.open_window("YouTube", "1080x660")
        win.minsize(820, 460)
        win.transient(api.root)
        win.protocol("WM_DELETE_WINDOW", self.close)
        win.bind("<Escape>", lambda e: self.close())
        win.bind("<Control-f>", lambda e: self._focus_entry())
        self.blank = ImageTk.PhotoImage(Image.new("RGB", (COVER, COVER), colors["TRACK_BG"]), master=win)
        ttk.Style().configure("YouTube.Treeview", rowheight=COVER + 8)

        side = ttk.Frame(win, style="Side.TFrame", width=190)
        side.pack(side="left", fill="y")
        side.pack_propagate(False)
        ttk.Label(side, text="YOUTUBE", style="SideHead.TLabel", padding=(16, 18, 0, 6)).pack(anchor="w")
        self.nav = tk.Listbox(side, height=len(PAGES), bg=colors["PANEL"], fg=colors["FG"],
                              selectbackground=colors["TRACK_BG"], selectforeground=colors["ACCENT"],
                              activestyle="none", borderwidth=0, highlightthickness=0,
                              font=("Segoe UI", 10), exportselection=False)
        self.nav.pack(fill="x", padx=8)
        self.nav.bind("<<ListboxSelect>>", self._on_nav)

        right = ttk.Frame(win)
        right.pack(side="left", fill="both", expand=True)
        self.title_label = ttk.Label(right, text="", style="View.TLabel", padding=(26, 14, 0, 4))
        self.title_label.pack(anchor="w")
        holder = ttk.Frame(right, padding=(26, 6, 22, 18))
        holder.pack(fill="both", expand=True)
        self.pages = [ttk.Frame(holder) for _ in PAGES]
        self._build_find(self.pages[0], colors)
        self._build_downloads(self.pages[1])
        self._build_settings(self.pages[2])
        self.page = 0
        self.refresh_downloads()
        self._paste_link()
        self._focus_entry()
        self.plugin.owned.refresh(self.mark_owned)
        self._poll()

    # ------------------------------------------------------------ pages
    def show_page(self, index):
        for page in self.pages:
            page.pack_forget()
        self.page = index
        if index == 2:
            self.check_ytdlp()
        self.pages[index].pack(fill="both", expand=True)
        self.title_label.configure(text=PAGES[index])
        self.nav.selection_clear(0, "end")
        self.nav.selection_set(index)

    def _on_nav(self, event=None):
        chosen = self.nav.curselection()
        if chosen:
            self.show_page(chosen[0])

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
            tree.column(column, width=width, minwidth=min(width, 60), stretch=stretch, anchor="w")
        return tree

    def _build_find(self, page, colors):
        top = ttk.Frame(page)
        top.pack(fill="x")
        ttk.Button(top, text="Find", style="Accent.TButton", takefocus=0,
                   command=self.find).pack(side="right", padx=(8, 0))
        box = tk.Frame(top, bg=colors["PANEL"])
        box.pack(side="left", fill="both", expand=True)
        self.entry = tk.Entry(box, bg=colors["PANEL"], fg=colors["FG"], insertbackground=colors["FG"],
                              selectbackground=colors["TRACK_BG"], selectforeground=colors["FG"],
                              relief="flat", font=("Segoe UI", 11))
        self.entry.pack(fill="both", expand=True, padx=10, pady=6)
        self.entry.bind("<Return>", lambda e: self.find())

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
        self.playlist_check = ttk.Checkbutton(      # only shown for a playlist
            bottom, text="Also make it a playlist in the player", variable=self.playlist_var, takefocus=0,
            command=self._playlist_box_changed)

        self.tree = self._table(page, [("song", "", 110, False), ("title", "TITLE", 250, True),
                                       ("artist", "ARTIST", 130, True), ("album", "ALBUM", 140, True), ("length", "LENGTH", 65, False),
                                       ("have", "IN YOUR LIBRARY", 135, False)],
                                "browse")
        self.tree.tag_configure("heading", font=("Segoe UI", 8, "bold"))
        self.tree.bind("<Button-1>", self._on_click)
        self.tree.bind("<Double-Button-1>", self._on_double_click)
        self.tree.bind("<Button-3>", self._on_right_click)
        self.tree.bind("<space>", self._on_space)
        self.tree.bind("<Return>", lambda e: self.add_ticked())
        self._update_ticks()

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
        self.down_tree = self._table(page, [("song", "", 80, False), ("title", "TITLE", 270, True),
                                            ("artist", "ARTIST", 130, True), ("status", "STATUS", 250, False)],
                                     "extended")
        self.down_tree.bind("<Double-Button-1>", lambda e: self.edit(self.down_tree.identify_row(e.y)))
        self.down_tree.bind("<Button-3>", self._on_right_click)
        self.down_tree.bind("<Delete>", lambda e: self.remove_selected())

    def _build_settings(self, page):
        ttk.Label(page, text="STANDARD DOWNLOAD FOLDER", style="Section.TLabel").pack(anchor="w", pady=(0, 6))
        self.folder_label = ttk.Label(page, wraplength=600, justify="left")
        self.folder_label.pack(anchor="w")
        buttons = ttk.Frame(page, padding=(0, 10, 0, 0))
        buttons.pack(anchor="w")
        self.choose_button = ttk.Button(buttons, takefocus=0, command=self.choose_folder)
        self.choose_button.pack(side="left")
        self.open_button = ttk.Button(buttons, text="Open folder", takefocus=0, command=self.open_folder)
        self.open_button.pack(side="left", padx=8)
        self.suggest_button = ttk.Button(page, takefocus=0,
                                         command=lambda: self._set_folder(self.plugin.suggested_folder()))
        self.folder_warning = ttk.Label(page, style="Muted.TLabel", wraplength=600, justify="left", text=(
            "This folder isn't in one of your music folders. Downloaded songs are still added to your "
            "library, but other songs you put there aren't."))
        self.layout_head = ttk.Label(page, text="HOW SONGS ARE SAVED", style="Section.TLabel")
        self.layout_head.pack(anchor="w", pady=(22, 6))
        table = ttk.Frame(page)
        table.pack(anchor="w")
        for row, (what, details) in enumerate((
                ("From an album", dict(title="One More Time", artist="Daft Punk", album="Discovery", track=1)),
                ("Without an album", dict(title="Machine Love", artist="Jamie Paige")),
                ("From a playlist", dict(title="Snowman", artist="Sia", playlist="Christmas", number=2, count=120)))):
            ttk.Label(table, text=what).grid(row=row, column=0, sticky="w", pady=2)
            ttk.Label(table, text=layout.song_path("", **details), style="Muted.TLabel").grid(
                row=row, column=1, sticky="w", padx=(18, 0))
        ttk.Label(page, text="YT-DLP", style="Section.TLabel").pack(anchor="w", pady=(22, 6))
        ttk.Label(page, style="Muted.TLabel", wraplength=600, justify="left", text=(
            "The program that gets songs from YouTube. YouTube changes often: if searching or "
            "downloading stops working, update it.")).pack(anchor="w")
        line = ttk.Frame(page, padding=(0, 8, 0, 0))
        line.pack(anchor="w")
        self.update_button = ttk.Button(line, text="Update", takefocus=0, command=self.update_ytdlp)
        self.update_button.pack(side="left")
        self.update_label = ttk.Label(line, text="")
        self.update_label.pack(side="left", padx=(12, 0))
        self._update_checked = False
        self.refresh_settings()

    # ------------------------------------------------------------ yt-dlp
    def check_ytdlp(self):
        """Once, when Settings is opened."""
        if self._update_checked:
            return
        self._update_checked = True
        self.update_label.configure(text="Checking the version…")
        self.update_button.state(["disabled"])
        self.api.run_in_background(updates.check, self._checked)

    def _checked(self, result, error):
        if self.win is None or self.plugin.updating:
            return
        if error is not None:
            text, newer = f"Can't check it: {error}", True
        else:
            have, newer = result
            text = f"Version {have}. " + (f"Version {newer} is available." if newer else
                                          "That's the newest." if newer is None else "Can't check for a newer one now.")
        self.update_label.configure(text=text)
        self.update_button.state(["disabled" if error is None and newer is None else "!disabled"])

    def update_ytdlp(self):
        if self.plugin.downloader.jobs or self.lookups:
            self.update_label.configure(text="Wait until searching and downloading is finished.")
            return
        self.update_label.configure(text="Updating… this can take a minute.")
        self.update_button.state(["disabled"])
        self.plugin.update_ytdlp()

    def updated(self, version, error):
        if error is None:
            self.update_label.configure(text=f"Updated to version {version}.")
        else:
            self.update_label.configure(text="Updating didn't work. The details are in the plugin log.")
            self.update_button.state(["!disabled"])

    # ------------------------------------------------------------ settings
    def refresh_settings(self):
        folder = self.plugin.folder
        self.folder_label.configure(text=folder or "Not chosen yet. Choose where your downloads should go.")
        self.choose_button.configure(text="Change…" if folder else "Choose a folder…")
        self.open_button.state(["!disabled" if folder else "disabled"])
        self.suggest_button.pack_forget()
        self.folder_warning.pack_forget()
        if not folder:
            self.suggest_button.configure(text=f"Use {self.plugin.suggested_folder()}")
            self.suggest_button.pack(anchor="w", pady=(8, 0), before=self.layout_head)
        elif not self.plugin.in_library():
            self.folder_warning.pack(anchor="w", pady=(10, 0), before=self.layout_head)

    def choose_folder(self):
        """Ask for the download folder. False: cancelled."""
        start = self.plugin.folder or self.plugin.suggested_folder()
        while not os.path.isdir(start) and os.path.dirname(start) != start:
            start = os.path.dirname(start)      # it's only made at the first download
        folder = filedialog.askdirectory(parent=self.win, title="Where should downloaded songs go?",
                                         initialdir=start)
        if folder:
            self._set_folder(os.path.normpath(folder))
        return bool(folder)

    def _set_folder(self, folder):
        self.plugin.change(folder=folder)
        self.refresh_settings()

    def open_folder(self):
        folder = self.plugin.folder
        if os.path.isdir(folder):
            os.startfile(folder)
        else:
            messagebox.showinfo("YouTube", "This folder doesn't exist yet. It's made when you "
                                "download the first song.", parent=self.win)

    # ------------------------------------------------------------ find
    def _focus_entry(self):
        self.show_page(0)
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
            self.status.configure(text="That link isn't a song or playlist on YouTube.")
        else:
            self._start(kind, value, whole)

    def _find_whole(self):
        self._start("playlist", self._whole, None)

    def _start(self, kind, value, whole):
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
        self.playlist_check.pack_forget()
        self.hint.pack(side="left", padx=(18, 0))
        self.add_to.pack(side="left", padx=(18, 0))
        self._update_ticks()
        self.status.configure(text="Searching…" if kind == "search" else "Looking up the link…")
        self.lookups = [lookup.Lookup(kind, value, self.results)]
        if kind == "search":
            self.lookups.append(lookup.MusicSearch(value, self.results))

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
            heading, text = MUSIC if song["music"] else VIDEOS
            if not self.tree.exists(heading):
                self.tree.insert("", 0 if song["music"] else "end", iid=heading, values=(text,), tags="heading")
            if song["music"]:
                place = sum(s["music"] for s in self.songs.values())    # below the heading and the others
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
        if have and count == 1:
            text = ("You already downloaded this song." if "same" in self.have[next(iter(self.songs))]
                    else "Found it, but you may already have this song.")
        elif have and self._kind != "search":
            text += f" You already have {have if have < count else 'all'} of them."
        if self._left_out:
            text += f" {plural(self._left_out, 'private or deleted video')} left out."
        self.status.configure(text=text)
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
        elif name and not list_id.startswith("UC") and not lookup.is_mix(self._value):
            self._playlist = name
            for song in songs:
                song.update(playlist=name, number=song["index"], count=max(song["list_count"], len(songs)))
            self.hint.pack_forget()           # no room for all of them
            self.add_to.pack_forget()
            self.playlist_check.pack(side="left", padx=(18, 0))

    # ------------------------------------------------------------ ticks
    def _on_click(self, event):
        row = self.tree.identify_row(event.y)
        if row in self.songs and self.tree.identify_region(event.x, event.y) in ("tree", "cell"):
            self._clicked = row, row in self.ticked
            self._toggle(row)

    def _on_double_click(self, event):
        row = self.tree.identify_row(event.y)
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
        if self.page == 1:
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
        return (song["title"], song["artist"], song["album"], fmt_length(song["length"]),
                HAVE[self.have[song["id"]][0]] if song["id"] in self.have else "")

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
        text = f"Download {plural(n)}" if n else "Make the playlist" if self._from_library() else "Download"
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

    def add_ticked(self):
        chosen = [song for row, song in self.songs.items() if row in self.ticked]
        ready = self._from_library()
        if not chosen and not ready:
            return
        if chosen and not self.plugin.folder and not self.choose_folder():      # the first time
            self.status.configure(text="Choose a download folder first.")
            return
        text = ""
        if ready:
            self.plugin.place(self._playlist, ready)
            text = f"{plural(len(ready))} you already have {'is' if len(ready) == 1 else 'are'} in the playlist. "
        for song in chosen:
            if self._playlist:
                song["app_playlist"] = self._playlist if self.playlist_var.get() else ""
            else:
                song["app_playlist"] = self._chosen_playlist()
        new = self.plugin.add_downloads(chosen)
        self._tick(self.songs, False)
        known = len(chosen) - new
        if new:
            text += f"{plural(new)} added to Downloads. "
        if known:
            text += f"{plural(known)} {'was' if known == 1 else 'were'} already on the list."
        self.status.configure(text=text.strip())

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
        labels = ("  ⌕   Find", "  ↓   Downloads" + (f"  ({to_do})" if to_do else ""), "  ⚙   Settings")
        if self.nav.get(0, "end") != labels:
            self.nav.delete(0, "end")
            self.nav.insert("end", *labels)
            self.nav.selection_set(self.page)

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
        self._load_covers()
        self.api.after(100, self._poll)

    def _load_covers(self):
        tree = self.down_tree if self.page == 1 else self.tree
        songs = {s["id"]: s for s in self.plugin.downloads} if self.page == 1 else self.songs
        rows = tree.get_children()
        first, last = tree.yview()
        for row in reversed(rows[int(first * len(rows)):int(last * len(rows)) + 1]):
            url = songs[row]["cover"] if row in songs else ""
            if url and url not in self.images:
                self.covers.want(url)
        while True:
            try:
                url, image = self.covers.results.get_nowait()
            except queue.Empty:
                return
            self.images[url] = photo = ImageTk.PhotoImage(image, master=self.win)
            for tree, songs in ((self.tree, self.songs.values()), (self.down_tree, self.plugin.downloads)):
                for song in songs:
                    if song["cover"] == url and tree.exists(song["id"]):
                        tree.item(song["id"], image=photo)

    # ------------------------------------------------------------ window
    def lift(self):
        if self.win.state() == "iconic":
            self.win.deiconify()
        self.win.lift()
        if self._paste_link():
            self._focus_entry()
        self.win.focus_force()

    def close(self):
        if self.win is None:
            return
        win, self.win, self.plugin.window = self.win, None, None
        for running in self.lookups:
            running.cancel()
        if self.editor is not None:
            self.editor.close()
        self.covers.close()
        win.destroy()
