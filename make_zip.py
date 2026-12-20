"""Make the zip file that the player's “Add a plugin…” takes: dist/youtube-<version>.zip."""

import json
import os
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.join(HERE, "youtube")


def make():
    with open(os.path.join(PLUGIN, "plugin.json"), encoding="utf-8") as f:
        version = json.load(f)["version"]
    os.makedirs(os.path.join(HERE, "dist"), exist_ok=True)
    path = os.path.join(HERE, "dist", f"youtube-{version}.zip")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name in sorted(os.listdir(PLUGIN)):
            if name.endswith((".py", ".json")):
                z.write(os.path.join(PLUGIN, name), f"youtube/{name}")
        z.write(os.path.join(HERE, "LICENSE"), "youtube/LICENSE")
    return path


if __name__ == "__main__":
    print(make())
