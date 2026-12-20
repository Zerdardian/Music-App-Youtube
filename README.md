# YouTube for Music Player

A plugin for [Music Player](https://github.com/Zerdardian/Music-App): finds songs on YouTube and YouTube Music, and downloads
them into your library with their details and cover.

## Install

It needs Music Player 1.20.0 or newer, `yt-dlp` and ffmpeg.

1. Run `python -m pip install yt-dlp`, and install [ffmpeg](https://ffmpeg.org/download.html).
2. In the player, open **Settings › Plugins › Downloaded** and press **Add a plugin…**. Choose the zip file of this plugin.
3. Turn it on, and choose your download folder in its settings.

The player tells you when there's a newer version, on that same page. Your settings stay.

Only download what you're allowed to: music that's yours, that's free to use, or that you have permission for.

## Make the zip file

`python make_zip.py` makes `dist/youtube-<version>.zip`. The player of everybody who has
this plugin looks at the version in `youtube/plugin.json` on the main branch: raise it when a new version is ready, and write in
[CHANGELOG.md](CHANGELOG.md) what's new.
