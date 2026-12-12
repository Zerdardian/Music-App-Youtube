"""Where a downloaded song is saved, inside the chosen download folder:

    artist/Daft Punk/Alive 2007/02 - Touch It.mp3     a song of an album
    artist/Jamie Paige/Machine Love.mp3               a song without one
    playlist/Christmas/001 - Sia - Snowman.mp3        a song of a playlist
"""

import os
import re

# Not allowed in Windows names: look-alikes in file names (as yt-dlp does), "_" in folder names.
LOOKALIKES = str.maketrans({"/": "\u29f8", "\\": "\u29f9", ":": "\uff1a", "*": "\uff0a", "?": "\uff1f",
                            '"': "\uff02", "<": "\uff1c", ">": "\uff1e", "|": "\uff5c"})
UNDERSCORES = str.maketrans(dict.fromkeys('/\\:*?"<>|', "_"))
RESERVED = re.compile(r"^(con|prn|aux|nul|com\d|lpt\d)(\.|$)", re.I)
MAX_NAME = 150
MAX_PATH = 245          # Windows' limit is 259; some room for " (2)" and ".part"


def safe(name, table=LOOKALIKES, longest=MAX_NAME):
    """A name Windows accepts for a file."""
    name = re.sub(r"[\x00-\x1f]", "", str(name or "")).translate(table)
    name = " ".join(name.split())[:longest].strip()
    if table is UNDERSCORES or not name.strip("."):
        name = name.rstrip(" .")        # a folder can't end in a dot; a file can ("Feel Good Inc..mp3")
    if RESERVED.match(name):
        name = "_" + name
    return name or "Unknown"


def safe_folder(name, longest=MAX_NAME):
    return safe(name, UNDERSCORES, longest)


def song_path(folder, title, artist, album="", track=None, playlist="", number=None, count=0):
    """The full path for a song. number, count: its place in the playlist and how many there are."""
    for longest in (MAX_NAME, 100, 70, 45, 30):     # shorter names only if the path gets too long
        if playlist:
            place = f"{number or 1:0{max(2, len(str(count)))}} - "
            parts = ("playlist", safe_folder(playlist, longest),
                     place + safe(f"{artist} - {title}" if artist else title, longest=longest))
        elif album:
            place = f"{track:02} - " if track else ""
            parts = ("artist", safe_folder(artist, longest), safe_folder(album, longest),
                     place + safe(title, longest=longest))
        else:
            parts = ("artist", safe_folder(artist, longest), safe(title, longest=longest))
        path = os.path.join(folder, *parts) + ".mp3"
        if len(path) <= MAX_PATH:
            break
    return path
