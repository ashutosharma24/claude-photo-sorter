"""The dashboard app.  python scripts/server.py   ->  http://127.0.0.1:8765

Serves dashboard/ plus a small local API so the page can do everything itself:
pick folders, peek at a folder, run the whole sort (scan, duplicates, Claude labels,
build folders) with live progress, edit folders, browse photos at full size, move a
photo to another folder, and open folders in Finder.
Listens on 127.0.0.1 only: nothing is reachable from other computers.
"""
import glob, hashlib, io, json, mimetypes, os, random, re, shutil, subprocess, sys, threading, time, urllib.parse
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(__file__))
from common import CATEGORIES, DATA, IMG, JEV_OUT, LABELS, ROOT, VID, WORK, clean_path, find_claude, load, save, sorted_copy

PORT = int(os.environ.get("PORT", 8765))
DASH = os.path.join(ROOT, "dashboard")
PEEK = os.path.join(DASH, "peek")
OVERRIDES = os.path.join(WORK, "overrides.json")
PEOPLE = os.path.join(DATA, "people.json")
REELS = os.path.join(DATA, "reels.json")
SCRIPTS = os.path.join(ROOT, "scripts")
PY = sys.executable
job = {"step": None, "running": False, "log": [], "code": None, "phase": None, "phases": [], "done": 0, "total": 0,
       "started": None, "phase_started": None, "timings": {}}


def has_jev_key():
    if os.environ.get("JEV_KEY") or os.environ.get("TYPESAFE_API_KEY"):
        return True
    env = os.path.join(ROOT, ".env")
    return os.path.exists(env) and bool(re.search(r"^(JEV_KEY|TYPESAFE_API_KEY)=\S", open(env).read(), re.M))


def state():
    inv = load(os.path.join(DATA, "inventory.json"), [])
    src = load(os.path.join(DATA, "source.json"), {})
    claude_files = glob.glob(os.path.join(LABELS, "*.json"))
    return {
        "categories": load(CATEGORIES, []),
        "source": src.get("source"), "limit": src.get("limit"), "sorted": src.get("sorted"),
        "files": len(inv), "bytes": sum(r["bytes"] for r in inv),
        "steps": {
            "scan": bool(inv),
            "dupes": os.path.exists(os.path.join(DATA, "dupes.json")),
            "label": bool(claude_files) or os.path.exists(JEV_OUT),
            "jev_labels": os.path.exists(JEV_OUT),
            "apply": bool(src.get("sorted")) and os.path.exists(os.path.join(DATA, "labels.json")),
            "faces": os.path.exists(PEOPLE),
            "reels": os.path.exists(REELS),
        },
        "jev_key": has_jev_key(),
        "claude_cli": bool(find_claude()),
        "people": people_summary(),
        "reels": [{k: r.get(k) for k in ("n", "key", "name", "title", "caption", "kind", "seconds", "cover")} for r in load(REELS, [])],
        "ffmpeg": bool(shutil.which("ffmpeg")),
        "overrides": len(load(OVERRIDES, {})),
        "job": {k: job[k] for k in ("step", "running", "code", "phase", "phases", "done", "total", "started", "phase_started", "timings")}
               | {"log": job["log"][-40:], "now": time.time(),
                  "faces_done": job.get("faces_done", 0), "faces_total": job.get("faces_total", 0)},
        "platform": sys.platform,
    }


def live_labels():
    """Labels written so far (Claude batches + confident Jev answers), for the live animation."""
    out = {}
    for f in sorted(glob.glob(os.path.join(LABELS, "*.json"))):
        out.update({str(k): v for k, v in load(f, {}).items()})
    for k, v in load(JEV_OUT, {}).items():
        if "key" in v and (v.get("confidence", 0) >= 0.7 or k not in out):
            out[k] = v["key"]
    return out


def people_summary():
    ppl = load(PEOPLE, {}).get("people", [])
    return {"groups": len([p for p in ppl if not p.get("hidden")]),
            "named": len([p for p in ppl if p.get("name") and not p.get("hidden")])}


def edit_people(body):
    """Name a person, hide a group ("not someone I know"), or merge two groups that are the same person."""
    data = load(PEOPLE)
    if not data:
        raise ValueError("Find faces first.")
    by = {p["key"]: p for p in data["people"]}
    if body.get("merge"):
        into, other = (by.get(k) for k in body["merge"])
        if not into or not other or into is other:
            raise ValueError("Pick two different people to merge.")
        import numpy as np
        a, b = np.array(into["center"]) * len(into["faces"]), np.array(other["center"]) * len(other["faces"])
        c = (a + b) / (np.linalg.norm(a + b) or 1)
        into.update(faces=into["faces"] + other["faces"], files=sorted(set(into["files"]) | set(other["files"])),
                    center=[round(float(x), 4) for x in c], name=into.get("name") or other.get("name", ""))
        data["people"].remove(other)
        data["people"].sort(key=lambda p: -len(p["files"]))
    else:
        p = by.get(body.get("key"))
        if not p:
            raise ValueError("That person is gone. Reload the page.")
        if "name" in body:
            name = str(body["name"]).strip()[:60]
            if any(ch in name for ch in r'/\:*?"<>|'):
                raise ValueError(r'A name cannot contain / \ : * ? " < > |')
            p["name"] = name
        if "hidden" in body:
            p["hidden"] = bool(body["hidden"])
    save(PEOPLE, data)
    return data


def clear_library():
    """A new folder (or sample size) means the old labels no longer match."""
    for f in (os.path.join(DATA, "labels.json"), os.path.join(DATA, "dupes.json"), JEV_OUT, OVERRIDES):
        if os.path.exists(f):
            os.remove(f)
    for d in (LABELS, os.path.join(WORK, "sheets"), os.path.join(WORK, "faces"), os.path.join(DATA, "faces")):
        shutil.rmtree(d, ignore_errors=True)
    for f in (PEOPLE, REELS, os.path.join(DATA, "reel_plan.json")):
        if os.path.exists(f):
            os.remove(f)
    shutil.rmtree(os.path.join(DATA, "reels"), ignore_errors=True)


def categories_fingerprint():
    return hashlib.sha1(open(CATEGORIES, "rb").read()).hexdigest()[:12]


def stream(cmd, side=None):
    """Run one script, keep its output for the log, and read PROGRESS lines.
    side: a step running alongside the others; its progress goes to job[side + "_done"] until it is the current phase."""
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")  # file names with any letters, on Windows too
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                         errors="replace", cwd=ROOT, env=env)
    for line in p.stdout:
        line = line.rstrip()
        m = re.match(r"PROGRESS (\d+) (\d+)", line)
        if m and side:
            job[side + "_done"], job[side + "_total"] = int(m.group(1)), int(m.group(2))
            if job.get("phase") == side:
                job["done"], job["total"] = job[side + "_done"], job[side + "_total"]
        elif m:
            job["done"], job["total"] = int(m.group(1)), int(m.group(2))
        else:
            job["log"].append(f"  [{side}] {line.strip()}" if side else line)
    return p.wait()


def start_job(step, phases, body):
    if job["running"]:
        raise RuntimeError("Something is already running. Wait for it to finish.")
    now = time.time()
    job.update(step=step, running=True, log=[f"$ {step}"], code=None, phase=None, phases=phases, done=0, total=0,
               started=now, phase_started=now, timings={})
    threading.Thread(target=body, daemon=True).start()


def run_phase(name, cmd):
    job.update(phase=name, done=0, total=0, phase_started=time.time())
    code = stream([PY, "-u"] + cmd)
    job["timings"][name] = round(time.time() - job["phase_started"], 1)
    return code


def sort_all(args):
    source = clean_path(args.get("source"))
    dest = (args.get("dest") or "").strip()
    limit = int(args.get("limit") or 0)
    labeler = args.get("labeler") or "claude"
    if not source or not os.path.isdir(os.path.expanduser(source)):
        raise ValueError("Choose the folder with your photos first.")
    if labeler == "claude" and not find_claude():
        raise ValueError("Claude Code is not installed, so it can't label the photos. Install it, or use Jev under Advanced.")
    if labeler == "jev" and not has_jev_key():
        raise ValueError("Add JEV_KEY=your-key to a .env file in this folder to use Jev.")
    src = load(os.path.join(DATA, "source.json"), {})
    have = os.path.exists(os.path.join(DATA, "inventory.json"))
    need_scan = not have or src.get("source") != os.path.expanduser(source) or int(src.get("limit") or 0) != limit
    faces = bool(args.get("faces"))
    phases = (["scan"] if need_scan else []) + ["dupes", "label", "apply"] + (["faces"] if faces else [])

    side = {}

    def body():
        def fail(code):
            if side.get("faces"):  # never leave face finding running unseen
                side["faces"].join()
            job.update(running=False, code=code)
        if need_scan:
            clear_library()
            if run_phase("scan", [os.path.join(SCRIPTS, "scan.py"), source] + (["--limit", str(limit)] if limit else [])):
                return fail(1)
        inv_f, dup_f = os.path.join(DATA, "inventory.json"), os.path.join(DATA, "dupes.json")
        if os.path.exists(dup_f) and os.path.getmtime(dup_f) >= os.path.getmtime(inv_f):
            job["log"].append("Duplicates: already found for this scan, skipped.")  # Try again only redoes what is left
        elif run_phase("dupes", [os.path.join(SCRIPTS, "dupes.py")]):
            return fail(1)
        if faces:  # faces only needs the scan and duplicates: find them while Claude labels and the folders are built
            job.update(faces_done=0, faces_total=0)

            def find():
                side["code"] = stream([PY, "-u", os.path.join(SCRIPTS, "faces.py")], side="faces")
            side["faces"] = threading.Thread(target=find, daemon=True)
            side["faces"].start()
        marker = os.path.join(LABELS, ".categories")
        if load(marker) != categories_fingerprint():  # folders changed since the last labels
            shutil.rmtree(LABELS, ignore_errors=True)
            if os.path.exists(JEV_OUT):
                os.remove(JEV_OUT)
        os.makedirs(LABELS, exist_ok=True)
        save(marker, categories_fingerprint())
        script = "label_jev.py" if labeler == "jev" else "label_claude.py"
        if run_phase("label", [os.path.join(SCRIPTS, script)]):
            total = len(load(os.path.join(DATA, "inventory.json"), []))
            if not total or len(live_labels()) < 0.95 * total:
                return fail(1)
            job["log"].append(f"A few files could not be labelled; they go to the catch-all folders.")
        if run_phase("apply", [os.path.join(SCRIPTS, "apply.py"), dest] + (["--move"] if args.get("move") else [])):
            return fail(1)
        if faces:
            job.update(phase="faces", done=job.get("faces_done", 0), total=job.get("faces_total", 0), phase_started=time.time())
            side["faces"].join()
            if side.get("code"):
                return fail(1)
        job.update(running=False, code=0, phase="done")
    start_job("sort", phases, body)


def run_single(step, args):
    cmds = {
        "scan": ["scan.py", args.get("source", "")] + (["--limit", str(args["limit"])] if args.get("limit") else []),
        "dupes": ["dupes.py"], "estimate": ["label_jev.py", "--estimate"], "jev": ["label_jev.py"],
        "claude": ["label_claude.py"], "apply": ["apply.py", args.get("dest", "")] + (["--move"] if args.get("move") else []),
        "faces": ["faces.py"], "regroup": ["faces.py", "--regroup"], "people": ["apply.py", args.get("dest", ""), "--people-only"],
        "reelplan": ["reels.py", "--plan"],
        "reels": ["reels.py", "--only", ",".join(str(k) for k in args.get("keys") or [])]
                 + (["--note", str(args["note"])[:400]] if str(args.get("note") or "").strip() else [])
                 + ([] if args.get("claude", True) else ["--no-claude"]),
    }
    if step not in cmds:
        raise ValueError("unknown step")

    def body():
        if step == "scan":
            clear_library()
        code = run_phase(step, [os.path.join(SCRIPTS, cmds[step][0])] + cmds[step][1:])
        job.update(running=False, code=code, phase="done" if code == 0 else step)
    start_job(step, [step], body)


def peek(source):
    """Count what is in a folder and make a few tiny previews, right after it is picked."""
    source = os.path.expanduser(clean_path(source))
    if not os.path.isdir(source):
        raise ValueError("That folder does not exist.")
    photos, videos, size, pics = 0, 0, 0, []
    for dp, dirs, fs in os.walk(source):
        dirs[:] = [d for d in dirs if not d.startswith(".") and not d.endswith(" (sorted)")]
        for f in fs:
            ext = os.path.splitext(f)[1].lower()
            if f.startswith("._"):
                continue
            if ext in IMG:
                photos += 1
                if ext in (".jpg", ".jpeg", ".png", ".heic", ".webp"):
                    pics.append(os.path.join(dp, f))
            elif ext in VID:
                videos += 1
            else:
                continue
            try:
                size += os.path.getsize(os.path.join(dp, f))
            except OSError:
                pass
    shutil.rmtree(PEEK, ignore_errors=True)
    os.makedirs(PEEK)
    from PIL import Image, ImageOps
    try:
        from pillow_heif import register_heif_opener
        register_heif_opener()
    except ImportError:
        pass
    out, stamp = [], int(time.time())
    for i, p in enumerate(random.Random(3).sample(pics, min(60, len(pics)))):
        try:
            with Image.open(p) as im:
                im.draft("RGB", (160, 160))
                im = ImageOps.exif_transpose(im).convert("RGB")
                s = min(im.size)
                im = im.crop(((im.width - s) // 2, (im.height - s) // 2, (im.width + s) // 2, (im.height + s) // 2)).resize((64, 64))
                im.save(os.path.join(PEEK, f"{i}.jpg"), quality=70)
                out.append(f"peek/{i}.jpg?{stamp}")
        except Exception:
            pass
    return {"source": source, "photos": photos, "videos": videos, "bytes": size, "previews": out,
            "suggested_dest": source + " (sorted)"}


def open_path(path, reveal=False):
    if sys.platform == "darwin":
        subprocess.run(["open", "-R", path] if reveal else ["open", path])
    elif sys.platform.startswith("win"):
        path = os.path.normpath(path)  # Explorer does not understand forward slashes
        subprocess.run(["explorer", "/select," + path] if reveal else ["explorer", path])
    else:
        subprocess.run(["xdg-open", os.path.dirname(path) if reveal else path])


def pick_folder(prompt):
    """Native folder picker (macOS or Windows), shown in front of the browser."""
    if sys.platform.startswith("win"):
        return pick_folder_windows(prompt)
    if sys.platform != "darwin":
        return None
    prompt = prompt.replace('"', "'")[:120]
    script = ('tell application (path to frontmost application as text)\n'
              f'  POSIX path of (choose folder with prompt "{prompt}")\n'
              'end tell')
    r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
    return r.stdout.strip().rstrip("/") or None


def pick_folder_windows(prompt):
    """The Windows folder picker, through PowerShell, kept on top of the browser."""
    script = (
        "Add-Type -AssemblyName System.Windows.Forms;"
        "$owner = New-Object System.Windows.Forms.Form -Property @{TopMost=$true; ShowInTaskbar=$false};"
        "$d = New-Object System.Windows.Forms.FolderBrowserDialog;"
        "$d.Description = $env:PICK_PROMPT; $d.ShowNewFolderButton = $true;"
        "if ($d.ShowDialog($owner) -eq 'OK') { [Console]::OutputEncoding = [Text.Encoding]::UTF8; $d.SelectedPath }")
    env = dict(os.environ, PICK_PROMPT=prompt[:120])  # passed as data, never pasted into the script
    r = subprocess.run(["powershell", "-NoProfile", "-STA", "-NonInteractive", "-Command", script],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", env=env,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return clean_path(r.stdout.strip()) or None


class H(SimpleHTTPRequestHandler):
    def __init__(self, *a, **k):
        super().__init__(*a, directory=DASH, **k)

    def log_message(self, *a):
        pass

    def send_json(self, obj, code=200):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def end_headers(self):
        if self.path.startswith(("/data/", "/peek/")) or self.path.endswith((".js", ".css", ".html")) or self.path == "/":
            self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        if u.path == "/api/state":
            return self.send_json(state())
        if u.path == "/api/labels":
            return self.send_json(live_labels())
        m = re.match(r"^/api/file/(\d+)$", u.path)
        if m:
            return self.send_original(int(m.group(1)))
        m = re.match(r"^/api/reel/(\d+)$", u.path)
        if m:
            reel = next((r for r in load(REELS, []) if r["n"] == int(m.group(1))), None)
            if not reel or not os.path.exists(reel["file"]):
                return self.send_error(404)
            return self.send_file(reel["file"], "video/mp4")
        return super().do_GET()

    def send_original(self, i):
        inv = load(os.path.join(DATA, "inventory.json"), [])
        rec = next((r for r in inv if r["id"] == i), None)
        path = rec and (rec["path"] if os.path.exists(rec["path"]) else sorted_copy(rec["path"]))
        if not path:
            return self.send_error(404)
        if rec["ext"] in (".heic", ".heif", ".tif", ".tiff", ".bmp"):  # browsers can't show these: convert
            from PIL import Image, ImageOps
            try:
                from pillow_heif import register_heif_opener
                register_heif_opener()
            except ImportError:
                pass
            im = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
            im.thumbnail((2400, 2400))
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=88)
            b = buf.getvalue()
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            return self.wfile.write(b)
        ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
        if rec["ext"] == ".mov":
            ctype = "video/mp4"  # most iPhone .mov files play fine as mp4
        self.send_file(path, ctype)

    def send_file(self, path, ctype):
        """Send a file, honouring Range requests so videos can seek."""
        size = os.path.getsize(path)
        start, end = 0, size - 1
        rng = self.headers.get("Range")
        if rng:
            m = re.match(r"bytes=(\d*)-(\d*)", rng)
            if m:
                start = int(m.group(1) or 0)
                end = min(int(m.group(2)) if m.group(2) else size - 1, size - 1)
        self.send_response(206 if rng else 200)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if rng:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        with open(path, "rb") as f:
            f.seek(start)
            left = end - start + 1
            try:
                while left > 0:
                    chunk = f.read(min(1 << 20, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def do_POST(self):
        if self.headers.get("Origin") not in (None, f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"):
            return self.send_json({"error": "forbidden"}, 403)  # only this page may call the API
        n = int(self.headers.get("Content-Length", 0) or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        p = urllib.parse.urlparse(self.path).path
        try:
            if p == "/api/sort":
                sort_all(body)
            elif p == "/api/run":
                run_single(body.get("step"), body)
            elif p == "/api/peek":
                return self.send_json(peek(body.get("source", "")))
            elif p == "/api/categories":
                cats = body["categories"]
                keys = [c["key"] for c in cats]
                if len(keys) != len(set(keys)) or not all(c.get("label") and c.get("kind") in ("photo", "video") for c in cats):
                    raise ValueError("Every folder needs a name.")
                if not any(c["kind"] == "photo" for c in cats) or not any(c["kind"] == "video" for c in cats):
                    raise ValueError("Keep at least one photo folder and one video folder.")
                save(CATEGORIES, cats)
                save(os.path.join(DATA, "categories.json"), cats)
            elif p == "/api/reels":  # delete one reel this tool made
                reels = load(REELS, [])
                gone = next((r for r in reels if r["n"] == int(body["delete"])), None)
                src = load(os.path.join(DATA, "source.json"), {})
                if gone:
                    reels_dir = os.path.join(src.get("sorted") or "-", "Reels")
                    if os.path.dirname(gone["file"]) == reels_dir and os.path.exists(gone["file"]):
                        os.remove(gone["file"])
                    cover = os.path.join(DATA, gone.get("cover", "-"))
                    if os.path.exists(cover):
                        os.remove(cover)
                    save(REELS, [r for r in reels if r is not gone])
            elif p == "/api/people":
                edit_people(body)
            elif p == "/api/move":
                ov = load(OVERRIDES, {})
                ov[str(body["id"])] = body["key"]
                save(OVERRIDES, ov)
                labels = load(os.path.join(DATA, "labels.json"), {})
                labels[str(body["id"])] = body["key"]
                save(os.path.join(DATA, "labels.json"), labels)
            elif p == "/api/open":
                src = load(os.path.join(DATA, "source.json"), {})
                if body.get("id") is not None:
                    rec = next(r for r in load(os.path.join(DATA, "inventory.json")) if r["id"] == int(body["id"]))
                    where = rec["path"] if os.path.exists(rec["path"]) else sorted_copy(rec["path"])
                    if not where:
                        raise ValueError("The original of this photo is gone, and no sorted copy was found.")
                    open_path(where, reveal=True)
                elif src.get("sorted"):
                    folder = body.get("folder")
                    path = os.path.join(src["sorted"], folder) if folder else src["sorted"]
                    open_path(path if os.path.isdir(path) else src["sorted"])
                else:
                    raise ValueError("Sort first, then the folders can be opened.")
            elif p == "/api/pick":
                return self.send_json({"path": pick_folder(body.get("prompt") or "Choose the folder with your photos")})
            else:
                return self.send_json({"error": "not found"}, 404)
        except Exception as e:
            return self.send_json({"error": str(e)}, 400)
        return self.send_json(state())


if __name__ == "__main__":
    os.makedirs(DATA, exist_ok=True)
    print(f"Photo sorter running at http://127.0.0.1:{PORT}  (Ctrl+C to stop)", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
