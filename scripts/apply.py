"""Step 4: build the folders.  python scripts/apply.py "/where/to/put/Sorted"

Reads labels from work/labels/*.json (Claude) and/or work/jev.json (Jev).
If both exist: Jev's answer wins when it is >= 70% confident, otherwise Claude's.
COPIES files into <output>/<Folder>/ and duplicates into <output>/_Review/duplicates/.
On a Mac (same disk) copies are APFS clones: instant and they take no extra space.
Originals are never moved, renamed or deleted. Also writes sorted.csv and duplicates.csv.

  --move   MOVE the originals into the folders instead of copying them (instant on the same
           drive, no extra space). The photos then leave the folder they were in.
"""
import csv, errno, glob, os, shutil, subprocess, sys, time

sys.path.insert(0, os.path.dirname(__file__))
from common import CATEGORIES, DATA, JEV_OUT, LABELS, WORK, categories, clean_path, folder_name, load, save

OVERRIDES = os.path.join(WORK, "overrides.json")
src_dir = clean_path(load(os.path.join(DATA, "source.json"), {}).get("source", ""))
default = os.path.join(os.path.dirname(src_dir), os.path.basename(src_dir) + " (sorted)") if src_dir else ""
dest = os.path.expanduser(sys.argv[1] if len(sys.argv) > 1 and sys.argv[1] else default)
if not dest:
    sys.exit('Usage: python scripts/apply.py "/where/to/put/Sorted"')
if src_dir and os.path.abspath(dest).startswith(os.path.abspath(src_dir) + os.sep):
    sys.exit("Put the sorted folders outside the photos folder, or the next scan would count them twice.")
recs = load(os.path.join(DATA, "inventory.json"))
MOVE = "--move" in sys.argv
cats = {c["key"]: c for c in categories()}
dupes = load(os.path.join(DATA, "dupes.json"), [])

claude = {}
for f in sorted(glob.glob(os.path.join(LABELS, "*.json"))):
    claude.update({str(k): v for k, v in load(f).items()})
jev = load(JEV_OUT, {})
if not claude and not jev:
    sys.exit("No labels yet. Label the files first (Claude: work/labels/*.json, or Jev: scripts/label_jev.py).")

labels, fixed, missing = {}, 0, 0
for r in recs:
    k = str(r["id"])
    j = jev.get(k, {})
    pick = j.get("key") if j.get("confidence", 0) >= 0.7 or k not in claude else claude.get(k)
    pick = pick or claude.get(k)
    if pick is None:
        missing += 1
    if pick not in cats or cats[pick]["kind"] != r["kind"]:  # photos only in photo folders, videos in video folders
        fallback = [c for c in cats.values() if c["kind"] == r["kind"]][-1]["key"]
        fixed += pick is not None
        pick = fallback
    labels[k] = pick

for k, v in load(OVERRIDES, {}).items():  # moves made by hand in the dashboard win
    if k in labels and v in cats:
        labels[k] = v

save(os.path.join(DATA, "labels.json"), labels)
src_info = load(os.path.join(DATA, "source.json"), {})
src_info["sorted"] = os.path.abspath(dest)
if MOVE:
    src_info["moved"] = True
save(os.path.join(DATA, "source.json"), src_info)
shutil.copy(CATEGORIES, os.path.join(DATA, "categories.json"))

dupe_of = {d: g for g in dupes for d in g["dupes"]}
byid = {r["id"]: r for r in recs}


def copy(src, dst):
    if sys.platform == "darwin" and subprocess.run(["cp", "-c", "-p", src, dst], capture_output=True).returncode == 0:
        return
    shutil.copy2(src, dst)


def move(src, dst):
    """Move a file (over dst if it exists). False if another program keeps it open (Windows): then it is left where it is."""
    for attempt in range(20):
        try:
            os.replace(src, dst)  # same drive: instant
            return True
        except PermissionError:  # open in another program, e.g. face finding reading it right now: wait a moment
            time.sleep(0.5)
        except OSError as e:
            if e.errno != errno.EXDEV and getattr(e, "winerror", None) != 17:
                raise
            shutil.copy2(src, dst)  # another drive: copy the whole file, then remove the original
            try:
                os.remove(src)
            except PermissionError:
                pass  # still open somewhere: the original stays, the sorted copy is complete
            return True
    return False


keep = {}  # (original, folder) -> its copy from last time: a file already in the right folder is left alone
old_copy = {}  # original -> its file in the sorted folders from last time (not People): used when the original is gone
now_at = {}  # original -> where it is in the sorted folders after this run (not People)
written, copied, lost, busy = set(), [0], [0], [0]


def is_people(folder):
    return folder.replace("\\", "/").split("/")[0] == "People"


def place(r, folder, wc, src=None):
    """Put one file into dest/folder (a new name if one is taken) and list it in sorted.csv.
    Copies it, or with --move moves the original. People folders always get a copy."""
    was = keep.pop((r["path"], folder), None)
    if was and os.path.isfile(os.path.join(dest, was)):
        if MOVE and not is_people(folder) and os.path.isfile(r["path"]):
            # copied by an earlier sort: the original takes the copy's place, so it is really moved
            # (and a copy cut short by a stopped run is replaced by the whole file)
            if move(r["path"], os.path.join(dest, was)):
                copied[0] += 1
            else:
                busy[0] += 1
        written.add(was)
        wc.writerow([was, folder, r["path"]])
        if not is_people(folder):
            now_at[r["path"]] = os.path.join(dest, was)
        return
    if src is None:  # the original, else where this run or the last one put it
        src = next((p for p in (r["path"], now_at.get(r["path"]), old_copy.get(r["path"])) if p and os.path.isfile(p)), None)
    if src is None:
        lost[0] += 1
        return
    out_dir = os.path.join(dest, folder)
    os.makedirs(out_dir, exist_ok=True)
    target = os.path.join(out_dir, r["name"])
    if os.path.exists(target):  # same name from another folder/year
        b, e = os.path.splitext(r["name"])
        target = os.path.join(out_dir, f"{b}__{r['id']}{e}")
    if not os.path.exists(target):
        ours = os.path.abspath(src).startswith(os.path.abspath(dest) + os.sep)  # our own copy from last time: move it along
        if not (not is_people(folder) and (MOVE or (ours and src == old_copy.get(r["path"]))) and move(src, target)):
            copy(src, target)  # a copy, or a move that could not happen because the file is open
        copied[0] += 1
    if not is_people(folder):
        now_at[r["path"]] = target
    written.add(os.path.relpath(target, dest))
    wc.writerow([os.path.relpath(target, dest), folder, r["path"]])


# named people only: unnamed groups and "not someone I know" get no folder
people = [p for p in load(os.path.join(DATA, "people.json"), {}).get("people", []) if p.get("name", "").strip() and not p.get("hidden")]
merged = {}
for p in people:  # two groups given the same name are one person
    key = folder_name(p["name"].strip()).lower()
    if key in merged:
        merged[key]["files"] = sorted(set(merged[key]["files"]) | set(p["files"]))
    else:
        merged[key] = {"name": p["name"].strip(), "files": list(p["files"])}
people = list(merged.values())


if "--people-only" in sys.argv:  # rebuild just People/<name>; every other folder stays as it is
    listing = os.path.join(dest, "sorted.csv")
    if not os.path.exists(listing):
        sys.exit("Build the folders first, then the People folders.")
    with open(listing, encoding="utf-8-sig") as f:
        head, *rows = list(csv.reader(f))
    for row in rows:
        if is_people(row[1]) and os.path.isfile(os.path.join(dest, row[0])):
            os.remove(os.path.join(dest, row[0]))
    for d, subdirs, files in os.walk(os.path.join(dest, "People"), topdown=False):
        if not os.listdir(d):
            os.rmdir(d)
    with open(listing, "w", newline="", encoding="utf-8") as fc:
        wc = csv.writer(fc)
        wc.writerow(head)
        wc.writerows(r for r in rows if not is_people(r[1]))
        # originals deleted to save space? the sorted copy of the same photo works just as well
        sorted_copy = {r[2]: os.path.join(dest, r[0]) for r in rows if not is_people(r[1])}
        todo = [(p, byid[i]) for p in people for i in p["files"] if i in byid and i not in dupe_of]
        lost, from_copies = 0, 0
        for n, (p, r) in enumerate(todo, 1):
            src = r["path"] if os.path.exists(r["path"]) else sorted_copy.get(r["path"])
            if src and os.path.exists(src):
                from_copies += src != r["path"]
                place(r, os.path.join("People", folder_name(p["name"])), wc, src)
            else:
                lost += 1
            if n % 10 == 0 or n == len(todo):
                print(f"PROGRESS {n} {len(todo)}", flush=True)
    print(f"People folders in {os.path.join(dest, 'People')}")
    if from_copies:
        print(f"  ({from_copies} photos were copied from the sorted folders because their originals are gone)")
    if lost:
        print(f"  ({lost} photos were skipped: neither the original nor a sorted copy was found)")
    for p in people:
        print(f"  {folder_name(p['name']):24} {sum(1 for i in p['files'] if i in byid and i not in dupe_of)}")
    sys.exit()

os.makedirs(dest, exist_ok=True)
old = os.path.join(dest, "sorted.csv")
part = old + ".part"  # written while sorting, becomes sorted.csv at the end: a stopped run never loses the list
old_rows = []
for listing in (old, part):  # sorting again: what is already in the right folder stays, only changes are copied
    if os.path.exists(listing):
        with open(listing, encoding="utf-8-sig") as f:
            old_rows += [row for row in csv.DictReader(f) if row.get("file")]
if old_rows:
    seen = set()
    old_rows = [row for row in old_rows if not (row["file"] in seen or seen.add(row["file"]))]
    for row in old_rows:
        keep[(row["original_path"], row["folder"])] = row["file"]
        if not is_people(row["folder"]):
            old_copy[row["original_path"]] = os.path.join(dest, row["file"])
old_files = [row["file"] for row in old_rows]
with open(part, "w", newline="", encoding="utf-8") as fc, \
     open(os.path.join(dest, "duplicates.csv"), "w", newline="", encoding="utf-8") as fd:
    wc, wd = csv.writer(fc), csv.writer(fd)
    wc.writerow(["file", "folder", "original_path"])
    wd.writerow(["duplicate", "kept_copy", "type", "duplicate_path", "kept_path"])
    for n, r in enumerate(recs, 1):
        folder = folder_name(cats[labels[str(r["id"])]]["label"])
        if r["id"] in dupe_of:
            g = dupe_of[r["id"]]
            k = byid[g["keep"]]
            wd.writerow([r["name"], k["name"], g["type"], r["path"], k["path"]])
            folder = os.path.join("_Review", "duplicates")
        place(r, folder, wc)
        if n % 25 == 0 or n == len(recs):
            print(f"PROGRESS {n} {len(recs)}", flush=True)
            fc.flush()  # a stopped run still lists what it already put in place
        if n % 500 == 0:
            print(f"  {'moved' if MOVE else 'copied'} {n}/{len(recs)}", flush=True)
    # People/<name>: one more copy of each photo for every named person in it (scripts/faces.py)
    for p in people:
        for i in p["files"]:
            if i in byid and i not in dupe_of:
                place(byid[i], os.path.join("People", folder_name(p["name"])), wc)

os.replace(part, old)
removed = 0
for row in old_rows:  # files from last time that belong nowhere now
    f = os.path.join(dest, row["file"])
    if row["file"] in written or not os.path.isfile(f):
        continue
    here = now_at.get(row["original_path"])
    # only ever delete a spare: the original is still there, or the file is safely in its new folder
    if os.path.exists(row["original_path"]) or (here and os.path.isfile(here) and os.path.abspath(here) != os.path.abspath(f)):
        os.remove(f)
        removed += 1
for d, subdirs, files in os.walk(dest, topdown=False):
    if d != dest and not os.listdir(d):
        os.rmdir(d)
if old_files:
    print(f"Already sorted files stayed where they were: {len(written) - copied[0]} kept, {copied[0]} {'moved' if MOVE else 'copied'}, {removed} spares removed", flush=True)
if busy[0]:
    print(f"  ({busy[0]} files were open in another program and stayed where they were; sort again to move them)", flush=True)
if lost[0]:
    print(f"  ({lost[0]} files were skipped: neither the original nor a sorted copy was found)", flush=True)

counts = {}
for r in recs:
    if r["id"] not in dupe_of:
        counts[labels[str(r["id"])]] = counts.get(labels[str(r["id"])], 0) + 1
print(f"Sorted into {dest}")
for k, c in cats.items():  # folders nothing went into are not made, so not listed either
    if counts.get(k):
        print(f"  {c['label']:24} {counts[k]}")
if dupe_of:
    print(f"  {'_Review/duplicates':24} {len(dupe_of)}")
for p in people:
    print(f"  {'People/' + folder_name(p['name']):24} {sum(1 for i in p['files'] if i in byid and i not in dupe_of)}")
if missing or fixed:
    print(f"  ({missing} files had no label and {fixed} had a wrong-type label; they went to the last folder of their kind)")
