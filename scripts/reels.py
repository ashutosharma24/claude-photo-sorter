"""Make several short vertical reels (1080x1920, 9:16) from the sorted photos and videos.

  python scripts/reels.py --plan                    # list the reels it could make (dashboard/data/reel_plan.json)
  python scripts/reels.py --only highlights,day:2026-10-03 --note "calm, no selfies"
                                                    # make just these; Claude reads the note
  python scripts/reels.py --no-claude               # pick the sharpest shots by itself instead
  python scripts/reels.py                           # the first 12 of the plan

Reels it plans, as long as there is enough for each:
  Highlights (the whole library), one per named person (People), one per day (dates from the
  file names or the photo's own date), and one per big folder (Travel and nature, Food...).
For each, Claude looks at a contact sheet of the best candidates, picks and orders 10-16 shots,
and writes a title and a caption. Photos get a slow zoom and are cropped around the faces in them;
videos give a 3 second clip. Reels are silent on purpose: add music in Instagram or TikTok, where
it is licensed. Writes <sorted folder>/Reels/*.mp4 and dashboard/data/reels.json. Reels made before are kept; making the same
reel again replaces it.
Photos are only read (from the original, or the sorted copy if the original was deleted).
"""
import datetime, glob, json, os, re, shutil, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor

os.environ.setdefault("OPENCV_LOG_LEVEL", "ERROR")
sys.path.insert(0, os.path.dirname(__file__))
from common import DATA, THUMBS, WORK, find_claude, folder_name, load, save, source_of

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps

try:
    from pillow_heif import register_heif_opener
    register_heif_opener()
except ImportError:
    pass
Image.MAX_IMAGE_PIXELS = None  # big panoramas are fine: they are shrunk first

W, H, FPS = 1080, 1920, 30
PHOTO_S, CLIP_S = 2.2, 3.0         # seconds per photo / per video clip
FADE = 8                           # frames of cross-fade between shots
TITLE_S = 2.2                      # seconds the title shows at the start
LO, HI = 10, 16                    # shots per reel
MIN_ITEMS = 10                     # a reel needs at least this many usable files to be made
CANDIDATES = 42                    # tiles on the contact sheet Claude chooses from
SKIP = re.compile(r"screenshot|screen recording|document|receipt|meme|saved post", re.I)
OUT = os.path.join(WORK, "reels")
REELS = os.path.join(DATA, "reels.json")
PLAN = os.path.join(DATA, "reel_plan.json")
FFMPEG = shutil.which("ffmpeg")


def progress(done, total):
    print(f"PROGRESS {done} {total}", flush=True)


# ---------- when was it taken ----------
NAME_DATE = re.compile(r"(20\d\d)[-_]?(\d\d)[-_]?(\d\d)[-_ ]?(\d\d)[-_.]?(\d\d)[-_.]?(\d\d)")


def taken(r, path):
    m = NAME_DATE.search(r["name"])
    if m:
        try:
            return datetime.datetime(*map(int, m.groups())).timestamp()
        except ValueError:
            pass
    if r["kind"] == "photo" and path:
        try:
            with Image.open(path) as im:
                s = im.getexif().get_ifd(0x8769).get(36867) or im.getexif().get(306)
            if s:
                return datetime.datetime.strptime(str(s)[:19], "%Y:%m:%d %H:%M:%S").timestamp()
        except Exception:
            pass
    if r["kind"] == "video" and path and FFMPEG:
        try:
            out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format_tags=creation_time", "-of", "csv=p=0", path],
                                 capture_output=True, text=True, timeout=20).stdout.strip()
            if out:
                return datetime.datetime.fromisoformat(out.replace("Z", "+00:00")).timestamp()
        except Exception:
            pass
    return None


# ---------- picking shots ----------
def sharpness(i):
    import cv2
    g = cv2.imread(os.path.join(THUMBS, f"{i}.jpg"), cv2.IMREAD_GRAYSCALE)
    return float(cv2.Laplacian(g, cv2.CV_64F).var()) if g is not None else 0.0


def spread_best(items, n, score):
    """The best item from each of n slices of time, so a reel covers the whole day or trip."""
    items = sorted(items, key=lambda r: r["when"] or 0)
    if len(items) <= n:
        return items
    edges = np.linspace(0, len(items), n + 1).astype(int)
    return [max(items[a:b], key=score) for a, b in zip(edges[:-1], edges[1:]) if b > a]


def sheet(items, path):
    C = 200
    rows = (len(items) + 5) // 6
    im = Image.new("RGB", (6 * C, rows * C), "white")
    d = ImageDraw.Draw(im)
    f = font(30)
    for k, r in enumerate(items):
        x, y = (k % 6) * C, (k // 6) * C
        with Image.open(os.path.join(THUMBS, f"{r['id']}.jpg")) as t:
            im.paste(t.convert("RGB").resize((C - 6, C - 6)), (x + 3, y + 3))
        tag = str(k + 1) + (f"  VIDEO {r.get('duration', 0):.0f}s" if r["kind"] == "video" else "")  # small numbers: easy to read
        d.rectangle((x + 3, y + 3, x + 14 + d.textlength(tag, font=f), y + 40), fill="black")
        d.text((x + 8, y + 4), tag, fill="yellow", font=f)
    im.save(path, quality=85)


def ask_claude(plan, sheet_path, n, note=""):
    claude = find_claude()
    if not claude:
        return None, "Claude Code is not installed"
    prompt = (
        f'You are editing a short vertical reel (Instagram / TikTok, 9:16) from someone\'s camera roll. '
        f'Working title: "{plan["title"]}" ({plan["about"]}).\n'
        f"Use the Read tool to look at this contact sheet: {sheet_path}\n"
        f"Each tile is numbered 1-{n} in its top-left corner; videos also say VIDEO and their length.\n"
        f"Pick {LO}-{HI} of the best tiles: sharp, well lit, varied (wide views, details, people, motion), no near-duplicates, "
        "nothing blurry, dark, accidental or a screenshot. Use 2-4 videos if there are good ones. Remember every shot is cropped "
        "to a tall 9:16 frame, so prefer shots whose subject survives that. Order them to tell the best story: "
        "a strong opening shot, a flow, a strong last shot.\n"
        "Then write a short title (at most 5 words) and an Instagram caption: one or two sentences, then 3-6 hashtags. "
        + (f"The person making the reel asked for this; follow it where the photos allow: {note}\n" if note else "")
        + "Don't guess who anyone is or name anyone; the only names you may use are ones already in the working title.\n"
        'Reply with only JSON, listing the tile numbers in order: {"title": "...", "caption": "...", "ids": [12, 7, ...]}')
    try:
        r = subprocess.run([claude, "-p", "--model", os.environ.get("CLAUDE_MODEL", "sonnet"), "--allowedTools", "Read",
                            "--strict-mcp-config", "--setting-sources", "project", "--no-session-persistence",
                            "--output-format", "json"], cwd=OUT, input=prompt, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=600)
        text = str(json.loads(r.stdout).get("result", "")) if r.stdout.strip().startswith("{") else (r.stdout or r.stderr)
        ans = None
        for m in re.finditer(r"\{", text):  # the first JSON object, even with words around it
            try:
                ans = json.JSONDecoder().raw_decode(text, m.start())[0]
                if isinstance(ans, dict) and "ids" in ans:
                    break
            except ValueError:
                pass
            ans = None
        if not ans or not ans.get("ids"):
            return None, " ".join(text.split())[:160] or "empty answer"
        return ans, None
    except Exception as e:
        return None, str(e)[:160]


# ---------- rendering ----------
def font(size):
    for f in ("segoeuib.ttf", "arialbd.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
              "/System/Library/Fonts/Helvetica.ttc", "DejaVuSans-Bold.ttf", "arial.ttf"):
        try:
            return ImageFont.truetype(f, size)
        except OSError:
            pass
    return ImageFont.load_default(size=size)


def title_layer(title):
    """The title over a soft dark band in the lower third, as a transparent layer."""
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    band = np.zeros((H, W), np.uint8)
    band[int(H * .55):] = np.linspace(0, 170, H - int(H * .55)).astype(np.uint8)[:, None]
    layer.putalpha(Image.fromarray(band))
    d = ImageDraw.Draw(layer)
    size, words = 104, title.split()
    while True:
        f = font(size)
        lines, line = [], ""
        for w_ in words:  # wrap to the width
            t = (line + " " + w_).strip()
            if d.textlength(t, font=f) > W - 140 and line:
                lines.append(line); line = w_
            else:
                line = t
        lines.append(line)
        if len(lines) <= 3 or size <= 60:
            break
        size -= 8
    y = int(H * .70) - len(lines) * size * 0.6
    for ln in lines:
        x = (W - d.textlength(ln, font=f)) / 2
        d.text((x + 3, y + 4), ln, font=f, fill=(0, 0, 0, 140))
        d.text((x, y), ln, font=f, fill=(255, 255, 255, 255))
        y += size * 1.18
    return layer


def focus(r, img_size, faces_by_file):
    """Where the crop should centre (0-1, 0-1): the faces in the photo, else a little above the middle."""
    fs = faces_by_file.get(r["id"])
    if not fs:
        return 0.5, 0.45
    scale = max(img_size) / min(1280, max(img_size))  # face boxes were found on a copy at most 1280 px
    xs = [(f[0] + f[2] / 2) * scale for f in fs]
    ys = [(f[1] + f[3] / 2) * scale for f in fs]
    return (min(xs) + max(xs)) / 2 / img_size[0], (min(ys) + max(ys)) / 2 / img_size[1]


def photo_frames(path, n, fx, fy, zoom_in):
    with Image.open(path) as im:
        im.draft("RGB", (2400, 2400))
        im = ImageOps.exif_transpose(im).convert("RGB")
    w, h = im.size
    if w / h > W / H:  # wider than 9:16: full height, slide across to the faces
        cw, ch = h * W / H, h
    else:              # taller: full width, slide down to the faces
        cw, ch = w, w * H / W
    x0 = min(max(fx * w - cw / 2, 0), w - cw)
    y0 = min(max(fy * h - ch / 2, 0), h - ch)
    base = im.resize((int(W * 1.12), int(H * 1.12)), Image.LANCZOS, box=(x0, y0, x0 + cw, y0 + ch))
    bw, bh = base.size
    px, py = (fx * w - x0) / cw * bw, (fy * h - y0) / ch * bh  # zoom towards the faces
    for k in range(n):
        t = k / max(1, n - 1)
        z = 1 + 0.10 * (t if zoom_in else 1 - t)
        vw, vh = bw / 1.12 / z * 1.0, bh / 1.12 / z
        cx = min(max(px, vw / 2), bw - vw / 2)
        cy = min(max(py, vh / 2), bh - vh / 2)
        yield base.resize((W, H), Image.BILINEAR, box=(cx - vw / 2, cy - vh / 2, cx + vw / 2, cy + vh / 2))


def clip_frames(path, duration):
    length = min(CLIP_S, max(1.0, duration or CLIP_S))
    start = max(0.0, min((duration or 0) * 0.3, (duration or 0) - length))
    p = subprocess.Popen([FFMPEG, "-v", "error", "-ss", f"{start:.2f}", "-t", f"{length:.2f}", "-i", path, "-an",
                          "-vf", f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps={FPS},format=rgb24",
                          "-f", "rawvideo", "-"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    size = W * H * 3
    try:
        while True:
            b = p.stdout.read(size)
            if len(b) < size:
                break
            yield Image.frombuffer("RGB", (W, H), b, "raw", "RGB", 0, 1)
    finally:
        p.stdout.close(); p.wait()


def render(reel, items, out_path, cover_path, faces_by_file):
    enc = subprocess.Popen([FFMPEG, "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS),
                            "-i", "-", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-shortest",
                            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-maxrate", "10M", "-bufsize", "20M", "-pix_fmt", "yuv420p",
                            "-c:a", "aac", "-b:a", "64k", "-movflags", "+faststart", out_path + ".part.mp4"],
                           stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    layer = title_layer(reel["title"])
    title_frames, prev, k, used = int(TITLE_S * FPS), None, 0, []
    try:
        for n, r in enumerate(items):
            path = source_of(r)
            if not path:
                continue
            if r["kind"] == "video":
                frames = clip_frames(path, r.get("duration"))
            else:
                with Image.open(path) as im:  # upright size, without decoding the photo
                    size = im.size[::-1] if im.getexif().get(0x0112, 1) in (5, 6, 7, 8) else im.size
                fx, fy = focus(r, size, faces_by_file)
                frames = photo_frames(path, int(PHOTO_S * FPS), fx, fy, zoom_in=n % 2 == 0)
            last, j = None, 0
            try:
                for j, fr in enumerate(frames):
                    if prev is not None and j < FADE:  # cross-fade from the last shot
                        fr = Image.blend(prev, fr, (j + 1) / (FADE + 1))
                    if k < title_frames:
                        a = min(1.0, (title_frames - k) / 12)  # fade the title out
                        lay = layer if a >= 1 else Image.fromarray((np.asarray(layer) * [1, 1, 1, a]).astype(np.uint8))
                        fr = Image.alpha_composite(fr.convert("RGBA"), lay).convert("RGB")
                        if k == 10:
                            fr.save(cover_path, quality=85)
                    enc.stdin.write(fr.tobytes())
                    last, k = fr, k + 1
            except Exception as e:  # one unreadable file should not spoil the reel
                print(f"  skipped {r['name']}: {str(e)[:100]}", flush=True)
            if last is not None:
                prev = last
                used.append(r["id"])
        enc.stdin.close()
        if enc.wait() != 0:
            raise RuntimeError(enc.stderr.read().decode(errors="replace")[-300:])
    except BaseException:
        enc.kill()
        raise
    os.replace(out_path + ".part.mp4", out_path)
    return used, round(k / FPS, 1)


# ---------- the plan ----------
def plan_reels(usable):
    """Every reel there is enough for, each with a stable key so the person can pick which to make."""
    by_id = {r["id"]: r for r in usable}
    cats = {c["key"]: c for c in load(os.path.join(DATA, "categories.json"), [])}
    labels = load(os.path.join(DATA, "labels.json"), {})
    highlights = [{"key": "highlights", "kind": "highlights", "title": "Highlights", "about": "the best of the whole camera roll", "pool": usable}]
    persons = []
    for p in load(os.path.join(DATA, "people.json"), {}).get("people", []):
        pool = [by_id[i] for i in p["files"] if i in by_id]
        if p.get("name", "").strip() and not p.get("hidden") and len(pool) >= MIN_ITEMS:
            persons.append({"key": f"person:{p['key']}", "kind": "person", "title": p["name"].strip(),
                            "about": f"photos of {p['name'].strip()}", "pool": pool})
    days, by_day = [], {}
    for r in usable:
        if r["when"]:
            by_day.setdefault(datetime.date.fromtimestamp(r["when"]), []).append(r)
    trips = []  # busy days, split into trips wherever more than 2 days pass without one
    for d in sorted(d for d, rs in by_day.items() if len(rs) >= MIN_ITEMS):
        if trips and (d - trips[-1][-1]).days <= 3:
            trips[-1].append(d)
        else:
            trips.append([d])
    trips = [t for t in trips if len(t) <= 14]  # a trip, not months of everyday photos
    for t in trips:
        for n, d in enumerate(t, 1):
            title = f"Day {n}" if len(trips) == 1 else f"{t[0]:%b %Y} · Day {n}"
            days.append({"key": f"day:{d.isoformat()}", "kind": "day", "title": title,
                         "about": f"day {n} of a {len(t)}-day trip, {d:%d %B %Y}", "date": f"{d:%d %b %Y}", "pool": by_day[d]})
    folders = []
    for key, c in cats.items():
        pool = [r for r in usable if labels.get(str(r["id"])) == key]
        if len(pool) >= MIN_ITEMS and not SKIP.search(c["label"] + " " + c.get("rule", "")) \
                and sum(r["ext"] == ".png" for r in pool) * 2 < len(pool):
            folders.append({"key": f"folder:{key}", "kind": "folder", "title": c["label"], "about": c.get("rule", c["label"]),
                            "emoji": c.get("emoji", ""), "pool": pool})
    folders.sort(key=lambda p: -len(p["pool"]))
    return highlights + persons + folders[:2] + days + folders[2:]


def usable_files():
    inv = load(os.path.join(DATA, "inventory.json"), [])
    dupes = {d for g in load(os.path.join(DATA, "dupes.json"), []) for d in g["dupes"]}
    os.makedirs(OUT, exist_ok=True)
    cache = load(os.path.join(OUT, "when.json"), {})
    usable = []
    for r in inv:
        if r["id"] in dupes or r.get("error"):
            continue
        path = source_of(r)
        if not path:
            continue
        r = dict(r)
        key = str(r["id"])
        if key not in cache:
            cache[key] = taken(r, path)
        r["when"] = cache[key]
        usable.append(r)
    save(os.path.join(OUT, "when.json"), cache)
    return usable


def arg(name, default=None):
    return sys.argv[sys.argv.index(name) + 1] if name in sys.argv and sys.argv.index(name) + 1 < len(sys.argv) else default


def main():
    src = load(os.path.join(DATA, "source.json"), {})
    dest = src.get("sorted")
    if not dest or not os.path.isdir(dest):
        sys.exit("Sort first: reels go next to the sorted folders.")
    print("Looking at what there is...", flush=True)
    usable = usable_files()
    plans = plan_reels(usable)
    if "--plan" in sys.argv:  # only list the reels it could make; the person picks
        save(PLAN, [{k: p[k] for k in ("key", "kind", "title", "about") if k in p} | {"count": len(p["pool"]), "date": p.get("date"),
                                                                                         "emoji": p.get("emoji")} for p in plans])
        print(f"{len(plans)} reels possible: " + ", ".join(p["title"] for p in plans), flush=True)
        return
    if not FFMPEG:
        sys.exit("Reels need ffmpeg. Mac: brew install ffmpeg   Windows: winget install Gyan.FFmpeg")
    use_claude = "--no-claude" not in sys.argv
    note = (arg("--note") or "").strip()[:400]
    if arg("--only"):
        want = arg("--only").split(",")
        plans = [p for p in plans if p["key"] in want]
    else:
        plans = plans[:int(arg("--max", 12))]
    if not plans:
        sys.exit("Pick at least one reel to make.")

    with ThreadPoolExecutor(8) as ex:
        sharp = dict(zip([r["id"] for r in usable], ex.map(sharpness, [r["id"] for r in usable])))
    faces_by_file = {}
    for f in load(os.path.join(WORK, "faces", "faces.json"), {}).get("faces", []):
        faces_by_file.setdefault(f["file"], []).append(f["box"])

    def score(r):  # sharp photos, a bonus for faces, videos long enough for a clip
        s = np.log1p(sharp.get(r["id"], 0))
        if r["kind"] == "video":
            s = s + (1 if (r.get("duration") or 0) >= 2 else -5)
        return s + (0.5 if r["id"] in faces_by_file else 0)

    total = len(plans) * 2
    print(f"Making {len(plans)} reels: " + ", ".join(p["title"] for p in plans), flush=True)

    # 1. choose shots (Claude, 3 at a time; falls back to the sharpest shots)
    def choose(k_plan):
        k, p = k_plan
        cand = spread_best([r for r in p["pool"] if r["ext"] != ".png"], CANDIDATES, score)
        ans, why = None, "Claude was not used"
        if use_claude:
            sp = os.path.join(OUT, f"sheet_{k:02d}.jpg")
            sheet(cand, sp)
            ans, why = ask_claude(p, sp, len(cand), note)
        if ans:
            nums = [int(i) for i in ans["ids"] if str(i).isdigit() and 1 <= int(i) <= len(cand)]
            ids = list(dict.fromkeys(cand[i - 1]["id"] for i in nums))[:HI]
            if LO // 2 <= len(ids) < LO:  # too few: add the best of the rest, spread over time, before the closing shot
                rest = spread_best([r for r in cand if r["id"] not in ids], LO - len(ids), score)
                ids = ids[:-1] + [r["id"] for r in rest] + ids[-1:]
        if not ans or len(ids) < LO // 2:
            if use_claude:
                print(f"  {p['title']}: Claude's pick was not usable ({why}), using the sharpest shots", flush=True)
            vids = sorted((r for r in cand if r["kind"] == "video" and (r.get("duration") or 0) >= 2), key=score)[-3:]
            pick = spread_best([r for r in cand if r["kind"] != "video"], 14 - len(vids), score) + vids
            ids = [r["id"] for r in sorted(pick, key=lambda r: r["when"] or 0)]
            ans = {"title": p["title"], "caption": ""}
        title = (ans.get("title") or p["title"]).strip()[:60]
        if p["kind"] == "day":  # keep the day in the name, so the reels read in order
            rest = re.sub(r"^\s*day\s*\d+\s*[:\-–—·,]?\s*", "", title, flags=re.I).strip()
            title = f'{p["title"]}: {rest}' if rest and rest.lower() != p["title"].lower() else p["title"]
        return {**p, "ids": ids, "title": title, "caption": (ans.get("caption") or "").strip()}

    chosen, done = [None] * len(plans), 0
    with ThreadPoolExecutor(3 if use_claude else 1) as ex:
        for k, res in zip(range(len(plans)), ex.map(choose, enumerate(plans))):
            chosen[k] = res
            done += 1
            progress(done, total)
            print(f"  picked {len(res['ids'])} shots for \"{res['title']}\"", flush=True)

    # 2. render. Reels made before are kept, except one made again from the same plan, which is replaced.
    reels_dir = os.path.join(dest, "Reels")
    covers = os.path.join(DATA, "reels")
    os.makedirs(reels_dir, exist_ok=True)
    os.makedirs(covers, exist_ok=True)
    keys = {c["key"] for c in chosen}
    out = []
    for old in load(REELS, []):
        if old.get("key") in keys:  # made again now: replace it
            if old.get("file") and os.path.dirname(old["file"]) == reels_dir and os.path.exists(old["file"]):
                os.remove(old["file"])
            if os.path.exists(os.path.join(DATA, old.get("cover", "-"))):
                os.remove(os.path.join(DATA, old["cover"]))
        elif os.path.exists(old.get("file", "")):
            out.append(old)
    save(REELS, out)
    by_id = {r["id"]: r for r in usable}
    n = max([r["n"] for r in out], default=0)
    for c in chosen:
        t0 = time.time()
        n += 1
        name = f"{n:02d} {folder_name(c['title'])}.mp4"
        path = os.path.join(reels_dir, name)
        try:
            used, secs = render(c, [by_id[i] for i in c["ids"]], path, os.path.join(covers, f"{n}.jpg"), faces_by_file)
        except Exception as e:
            print(f"  could not make \"{c['title']}\": {str(e)[:200]}", flush=True)
            continue
        out.append({"n": n, "key": c["key"], "file": path, "name": name, "title": c["title"], "caption": c["caption"],
                    "kind": c["kind"], "items": used, "seconds": secs, "cover": f"reels/{n}.jpg"})
        save(REELS, out)
        done += 1
        progress(done, total)
        print(f"  made {name} ({secs:.0f}s, {len(used)} shots) in {time.time() - t0:.0f}s", flush=True)
    for f in glob.glob(os.path.join(reels_dir, "*.part.mp4")):
        os.remove(f)
    print(f"Done. {len(out)} reels in {reels_dir}. They are silent: add music in Instagram or TikTok.", flush=True)
    if not any(r["key"] in keys for r in out):
        sys.exit(1)


if __name__ == "__main__":
    main()
