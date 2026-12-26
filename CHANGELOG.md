# Changelog

What's new in the YouTube plugin for Music Player, newest first.

**1.5.0** (2026-12-26)
- Better versions in the player (Music Player 1.28.0): a song that sounds poor (cut off, mono, a low MP3 or one made from a
  poorer file) is looked up on YouTube Music, and “Download it” gets the song from there, also though the library has the poor
  one. A file that was made from YouTube already isn't looked up again: that's what YouTube has.

**1.4.0** (2026-12-23)
- SoundCloud too: Find has a choice where to look (Everywhere, YouTube Music, YouTube or SoundCloud), and a link to SoundCloud
  works as one to YouTube. Only songs that SoundCloud lets everybody play.
- A long mix with chapters: select it in Find, and choose “A song for each chapter” or “One song”. The chapters go into one
  album folder named after the mix, with the same cover; double-click a chapter to change its name first.
- Song requests (!sr) take a link to a song on SoundCloud too (Twitch 1.10.3).

**1.3.2** (2026-12-20)
- The player finds new versions of this plugin by itself now: Settings › Plugins › Downloaded. Tick “Update by itself” there if you
  don't want to press a button for them.

**1.3.1** (2026-12-20)
- The plugin has a place of its own now, and no longer comes with the player. It works the same, and keeps your settings,
  your list of downloads and the playlists you follow.
- New versions come as a zip file: Settings › Plugins › Downloaded › “Add a plugin…”. Needs Music Player 1.20.0.

**1.3.0** (2026-12-15)
- Follow a playlist: tick “Follow this playlist” under a YouTube playlist on the Find page. Songs that are
  added to it later download by themselves, also into the player's playlist. Followed playlists are
  checked every 6 hours while the player runs, and are on the new Followed page, with Check now and
  Stop following. A song you have already is taken from your library; a song that's taken off the
  playlist on YouTube stays in yours.
- Cut out parts that aren't the song: Settings › Plugins › YouTube. With SponsorBlock (parts that other
  people marked), talking, intros, outros and sponsors are cut out of music videos. Off until you turn
  it on; Downloads says how much was cut out.
- Right-click an album › “Find the rest on YouTube…”: the album on YouTube Music, with only the songs you
  don't have yet ticked. They get the album's name and artist, so they join it, and go into the same
  folder.
- Right-click a song › “Find on YouTube…”: a search for its artist and title.
- Listen first: ▶ Listen next to a song on the Find page plays 30 seconds of it (from 1:00, earlier in a
  short song) without downloading it. Your music pauses meanwhile. ■ Stop, Esc or closing the panel
  stops it.
- Needs Music Player 1.19.14.

**1.2.0** (2026-12-15)
- Its settings, such as the folder for downloads and updating yt-dlp, are in Settings › Plugins ›
  YouTube.
- Find and Downloads are a tool in the player's Tools panel now, instead of a window of their own.

**1.1.2** (2026-12-15)
- Songs that viewers request go before the rest of the list, so they don't wait for a big playlist.
- Fixed: if a viewer took back a request for a song you were downloading yourself, your download stopped
  too.

**1.1.1** (2026-12-14)
- The Twitch plugin can say in your own words why a requested link doesn't work.

**1.1.0** (2026-12-14)
- A block for your own layout: every download with a bar, how many are done, and “Try again” when one
  failed. A long list scrolls. Needs Music Player 1.18.0.
- Downloads songs that viewers request with a link to YouTube or Spotify, together with the Twitch
  plugin.

**1.0.0** (2026-12-12)
- Searches YouTube Music and YouTube, and downloads songs, albums and playlists as MP3 with details
  and cover.
- Recognises songs you already have.
