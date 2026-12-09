"""Shared paths and helpers. Everything the tool writes lives inside this repo:
  dashboard/data/   inventory, thumbnails, labels (what the dashboard reads)
  work/             contact sheets and raw labels (scratch)
Your original photos are only ever read, never changed.
"""
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "dashboard", "data")
THUMBS = os.path.join(DATA, "thumbs")
WORK = os.path.join(ROOT, "work")
LABELS = os.path.join(WORK, "labels")      # Claude writes one JSON per batch here
JEV_OUT = os.path.join(WORK, "jev.json")   # Jev labels (optional)
CATEGORIES = os.path.join(ROOT, "categories.json")

IMG = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".gif", ".bmp", ".tif", ".tiff"}
VID = {".mov", ".mp4", ".m4v", ".3gp", ".avi", ".mkv", ".webm"}

_copies = {"key": None, "map": {}}


def sorted_copy(original):
    """Where the sorted copy of an original is, for when the original was deleted (read from sorted.csv)."""
    dest = load(os.path.join(DATA, "source.json"), {}).get("sorted")
    listing = dest and os.path.join(dest, "sorted.csv")
    if not listing or not os.path.exists(listing):
        return None
    lists = [p for p in (listing, listing + ".part") if os.path.exists(p)]  # .part: a sort writing it right now
    key = tuple((p, os.path.getmtime(p)) for p in lists)
    if _copies["key"] != key:
        import csv
        rows = []
        for p in lists:
            with open(p, encoding="utf-8-sig") as f:
                rows += [r for r in list(csv.reader(f))[1:] if len(r) >= 3]
        _copies.update(key=key, map={r[2]: os.path.join(dest, r[0]) for r in rows
                                     if not r[1].replace("\\", "/").startswith("People")})
    p = _copies["map"].get(original)
    return p if p and os.path.exists(p) else None


def source_of(rec):
    """The file to read for an inventory record: the original, or its sorted copy if the original is gone."""
    return rec["path"] if os.path.exists(rec["path"]) else sorted_copy(rec["path"])


def load(path, default=None):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=1)


def folder_name(label):
    """A folder label as a name that works on Mac and Windows (the dashboard uses the same rule)."""
    return "".join("-" if ch in r'/\:*?"<>|' else ch for ch in label.replace("&", "and")).strip(" .") or "Folder"


def clean_path(p):
    """Trim a trailing slash or backslash, but keep a drive root like C:/ intact."""
    p = (p or "").strip()
    q = p.rstrip("/\\")
    return p if not q or q.endswith(":") else q


def find_claude():
    """The claude command, also where the Windows and Mac installers put it when it is not on PATH."""
    import shutil
    found = shutil.which("claude")
    if found:
        return found
    for p in (os.path.expanduser("~/.local/bin/claude.exe"), os.path.expanduser("~/.local/bin/claude"),
              os.path.join(os.environ.get("APPDATA", ""), "npm", "claude.cmd")):
        if os.path.isfile(p):
            return p
    return None


def categories():
    cats = load(CATEGORIES)
    keys = [c["key"] for c in cats]
    assert len(keys) == len(set(keys)), "categories.json has duplicate keys"
    for kind in ("photo", "video"):
        assert any(c["kind"] == kind for c in cats), f"categories.json needs at least one {kind} folder"
    return cats
