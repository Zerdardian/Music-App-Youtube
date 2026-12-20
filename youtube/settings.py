"""The YouTube plugin's page in Settings: the download folder, how songs are saved, cutting out parts that
aren't the song, and yt-dlp."""

import os
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import layout, updates
from .downloads import CUTS


def ask_folder(plugin, parent):
    """Ask for the download folder. False: cancelled."""
    start = plugin.folder or plugin.suggested_folder()
    while not os.path.isdir(start) and os.path.dirname(start) != start:
        start = os.path.dirname(start)      # it's only made at the first download
    folder = filedialog.askdirectory(parent=parent, title="Where should downloaded songs go?", initialdir=start)
    if folder:
        plugin.change(folder=os.path.normpath(folder))
        if plugin.settings_page is not None:
            plugin.settings_page.refresh_settings()
    return bool(folder)


class SettingsPage:
    def __init__(self, plugin, host):
        self.plugin, self.api, self.win = plugin, plugin.api, host.win
        self.alive = True
        self._build(host.frames[0])

    def shown(self, index):
        self.check_ytdlp()

    def closed(self):
        self.alive = False
        self.plugin.settings_page = None

    def _build(self, page):
        ttk.Label(page, text="STANDARD DOWNLOAD FOLDER", style="Section.TLabel").pack(anchor="w", pady=(0, 6))
        self.folder_label = ttk.Label(page, wraplength=560, justify="left")
        self.folder_label.pack(anchor="w")
        buttons = ttk.Frame(page, padding=(0, 10, 0, 0))
        buttons.pack(anchor="w")
        self.choose_button = ttk.Button(buttons, takefocus=0, command=self.choose_folder)
        self.choose_button.pack(side="left")
        self.open_button = ttk.Button(buttons, text="Open folder", takefocus=0, command=self.open_folder)
        self.open_button.pack(side="left", padx=8)
        self.suggest_button = ttk.Button(page, takefocus=0,
                                         command=lambda: self._set_folder(self.plugin.suggested_folder()))
        self.folder_warning = ttk.Label(page, style="Muted.TLabel", wraplength=560, justify="left", text=(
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
        self._build_cut(page)
        ttk.Label(page, text="YT-DLP", style="Section.TLabel").pack(anchor="w", pady=(22, 6))
        ttk.Label(page, style="Muted.TLabel", wraplength=560, justify="left", text=(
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

    # ------------------------------------------------------------ cutting out parts
    def _build_cut(self, page):
        settings = self.plugin.settings
        ttk.Label(page, text="CUT OUT PARTS THAT AREN'T THE SONG", style="Section.TLabel").pack(anchor="w", pady=(22, 6))
        self.cut_var = tk.BooleanVar(self.win, settings["cut"])
        ttk.Checkbutton(page, text="Cut them out of music videos", variable=self.cut_var, takefocus=0,
                        command=self._cut_changed).pack(anchor="w")
        ttk.Label(page, style="Muted.TLabel", wraplength=560, justify="left", text=(
            "With SponsorBlock: parts that other people marked. Only for YouTube videos, not for YouTube Music "
            "songs, which have none.")).pack(anchor="w", padx=(24, 0))
        parts = ttk.Frame(page, padding=(24, 6, 0, 0))
        parts.pack(anchor="w")
        self.part_vars, self.part_checks = {}, []
        for name, text in (("talking", "Talking and other parts that aren't music"),
                           ("intro", "Intro, before the song starts"), ("outro", "Outro, after the song ends"),
                           ("sponsors", "Sponsors and asking to subscribe")):
            self.part_vars[name] = var = tk.BooleanVar(self.win, name in settings["cut_parts"])
            check = ttk.Checkbutton(parts, text=text, variable=var, takefocus=0, command=self._cut_changed)
            check.pack(anchor="w", pady=1)
            self.part_checks.append(check)
        ttk.Label(page, style="Muted.TLabel", wraplength=560, justify="left", text=(
            "Needs ffmpeg, like the downloads themselves. Only the video's id is sent to SponsorBlock.")).pack(
            anchor="w", pady=(6, 0))
        self._show_parts()

    def _cut_changed(self):
        self.plugin.change(cut=self.cut_var.get(),
                           cut_parts=[name for name in CUTS if self.part_vars[name].get()])
        self._show_parts()

    def _show_parts(self):
        for check in self.part_checks:
            check.state(["!disabled" if self.cut_var.get() else "disabled"])

    # ------------------------------------------------------------ yt-dlp
    def check_ytdlp(self):
        """Once, when the page is first shown."""
        if self._update_checked:
            return
        self._update_checked = True
        self.update_label.configure(text="Checking the version…")
        self.update_button.state(["disabled"])
        self.api.run_in_background(updates.check, self._checked)

    def _checked(self, result, error):
        if not self.alive or self.plugin.updating:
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
        window = self.plugin.window
        if self.plugin.downloader.jobs or window is not None and window.lookups:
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
        return ask_folder(self.plugin, self.win)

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
