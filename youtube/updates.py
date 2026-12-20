"""Which yt-dlp is installed, is there a newer one, and installing it. YouTube changes
often; an older yt-dlp then can't download (everything), and a newer one can."""

import json
import re
import subprocess
import sys
import urllib.request

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _numbers(version):
    """"2026.12.10.232943.dev0" -> (2026, 12, 10, 232943)"""
    return tuple(int(n) for n in re.findall(r"\d+", re.sub(r"\.?dev\d*$", "", version)))


def _run(*args, timeout=60):
    return subprocess.run([sys.executable, "-m", *args], stdin=subprocess.DEVNULL, capture_output=True,
                          encoding="utf-8", errors="replace", timeout=timeout, creationflags=NO_WINDOW)


def installed():
    """The installed version (asked separately, so it's right after an update too)."""
    result = _run("yt_dlp", "--ignore-config", "--version")
    if result.returncode:
        raise RuntimeError("yt-dlp doesn't start")
    return result.stdout.strip()


def newest():
    with urllib.request.urlopen("https://pypi.org/pypi/yt-dlp/json", timeout=15) as reply:
        releases = json.load(reply)["releases"]
    return max((v for v, files in releases.items() if files and not all(f.get("yanked") for f in files)),
               key=_numbers)


def check():
    """(installed version, newer version or None). The second is "" if that can't be checked."""
    have = installed()
    try:
        latest = newest()
    except Exception:
        return have, ""
    return have, latest if _numbers(latest) > _numbers(have) else None


def update():
    """Install the newest yt-dlp; returns its version."""
    result = _run("pip", "install", "--upgrade", "--pre", "--disable-pip-version-check", "yt-dlp[default]",
                  timeout=600)
    if result.returncode:
        raise RuntimeError((result.stderr or result.stdout).strip()[-1500:])
    return installed()
