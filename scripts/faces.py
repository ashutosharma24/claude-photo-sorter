"""Optional step: group photos by the people in them.  python scripts/faces.py

Runs entirely on this computer with OpenCV's face models (downloaded once into models/):
  YuNet finds the faces  (MIT license)   https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet
  SFace turns each face into a fingerprint of 128 numbers  (Apache 2.0)
        https://github.com/opencv/opencv_zoo/tree/main/models/face_recognition_sface
Faces whose fingerprints are close are grouped as one person. Nothing is uploaded and
Claude never sees the faces. The groups have no names until you type them in the dashboard.

  python scripts/faces.py              # find faces (only in photos not checked yet), then group them
  python scripts/faces.py --regroup    # group again without looking at the photos again

Writes:
  work/faces/faces.json + emb.npy   every face found: which file, where, and its fingerprint
  dashboard/data/faces/<n>.jpg      a small crop of each face, for the dashboard
  dashboard/data/people.json        the groups ("people"), with any names you gave them
Face fingerprints are biometric data: they stay in work/ and dashboard/data/, which are never committed.
Videos are skipped for now. Photos are only read, never changed.
"""
import hashlib, os, sys, time, urllib.request, warnings
from collections import deque
from concurrent.futures import ThreadPoolExecutor

os.environ.setdefault("OPENCV_LOG_LEVEL", "ERROR")  # OpenCV 5 prints harmless backend warnings otherwise
sys.path.insert(0, os.path.dirname(__file__))
from common import DATA, ROOT, WORK, load, save, source_of

import numpy as np

try:
    import cv2
except ImportError:
    sys.exit("OpenCV is not installed. Run setup again (it installs opencv-python-headless).")
from PIL import Image, ImageOps

warnings.simplefilter("ignore", Image.DecompressionBombWarning)  # big panoramas are fine: they are shrunk first

try:
    from pillow_heif import register_heif_opener
    register_heif_opener()
except ImportError:
    pass

MODELS = os.path.join(ROOT, "models")
ZOO = "https://github.com/opencv/opencv_zoo/raw/main/models/"
DETECTOR = ("face_detection_yunet_2023mar.onnx", ZOO + "face_detection_yunet/face_detection_yunet_2023mar.onnx",
            "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4")
RECOGNIZER = ("face_recognition_sface_2021dec.onnx", ZOO + "face_recognition_sface/face_recognition_sface_2021dec.onnx",
              "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79")

FACES = os.path.join(WORK, "faces")
CROPS = os.path.join(DATA, "faces")
PEOPLE = os.path.join(DATA, "people.json")

MAX_SIDE = 1280      # photos are shrunk to this before looking for faces (fast, still finds faces in group shots)
MIN_SCORE = 0.85     # how sure the detector must be that it is a face
MIN_FACE = 40        # px at MAX_SIDE: smaller faces are too blurry to recognise
# Tuned on LFW (40 people + 300 strangers seen once): at 0.45 / 0.50 no stranger and no wrong person was
# grouped, and 98% of each person's photos ended up in one group. Looser lets strangers in (0.36: 38 of 300).
# Erring strict is on purpose: two groups of one person are merged with one click, a mixed group can't be split.
JOIN = 0.45          # cosine similarity to a group's average face to join it (SFace's own same-person line is 0.363)
MERGE = 0.50         # two groups this similar are the same person
MIN_PHOTOS = 3       # a group needs this many photos to be shown as a person
NAME_KEEP = 0.55     # after regrouping, a group this close to a named old group keeps its name


def model(name, url, digest):
    path = os.path.join(MODELS, name)
    if not os.path.exists(path):
        os.makedirs(MODELS, exist_ok=True)
        print(f"Downloading the face model {name} (once)...", flush=True)
        tmp = path + ".part"
        urllib.request.urlretrieve(url, tmp)
        got = hashlib.sha256(open(tmp, "rb").read()).hexdigest()
        if got != digest:
            os.remove(tmp)
            sys.exit(f"The downloaded {name} does not match its checksum, so it was not used. Try again later.")
        os.replace(tmp, path)
    return path


T = Image.Transpose
UPRIGHT = {2: T.FLIP_LEFT_RIGHT, 3: T.ROTATE_180, 4: T.FLIP_TOP_BOTTOM, 5: T.TRANSPOSE, 6: T.ROTATE_270, 7: T.TRANSVERSE, 8: T.ROTATE_90}


def load_bgr(path):
    with Image.open(path) as im:
        im.draft("RGB", (MAX_SIDE, MAX_SIDE))  # fast JPEG decode at a smaller size
        orient = im.getexif().get(0x0112, 1)
        im = im.convert("RGB")
        im.thumbnail((MAX_SIDE, MAX_SIDE))  # shrink first, then turn upright: much cheaper
        if orient in UPRIGHT:  # same turns as ImageOps.exif_transpose
            im = im.transpose(UPRIGHT[orient])
        return np.ascontiguousarray(np.asarray(im)[:, :, ::-1])


def loaded(rows, workers):
    """Decode photos on several threads (decoding, not face finding, is the slow part), in order, a few ahead."""
    def one(r):
        for attempt in range(12):
            try:
                return r, load_bgr(source_of(r) or r["path"]), None
            except Exception as e:
                p = source_of(r)
                if attempt == 11 or (p and os.path.isfile(p) and p == r["path"]):  # there and unreadable: a real error
                    return r, None, e
                time.sleep(3)  # moved into the sorted folders just now (Move, while faces run alongside): look again
    with ThreadPoolExecutor(workers) as ex:
        ahead = deque(ex.submit(one, r) for r in rows[:workers * 2])
        nxt = workers * 2
        while ahead:
            yield ahead.popleft().result()
            if nxt < len(rows):
                ahead.append(ex.submit(one, rows[nxt])); nxt += 1


def find_faces():
    inv = load(os.path.join(DATA, "inventory.json"), [])
    if not inv:
        sys.exit("Scan a folder first.")
    dupes = {d for g in load(os.path.join(DATA, "dupes.json"), []) for d in g["dupes"]}
    photos = [r for r in inv if r["kind"] == "photo" and r["id"] not in dupes and not r.get("error")]

    meta = load(os.path.join(FACES, "faces.json"), {"done": [], "faces": []})
    emb_path = os.path.join(FACES, "emb.npy")
    embs = list(np.load(emb_path)) if os.path.exists(emb_path) and meta["faces"] else []
    done = set(meta["done"])
    todo = [r for r in photos if r["id"] not in done]
    if not todo:
        print(f"All {len(photos)} photos were already checked for faces.", flush=True)
        return meta, np.array(embs, dtype=np.float32).reshape(-1, 128)

    det = cv2.FaceDetectorYN.create(model(*DETECTOR), "", (320, 320), MIN_SCORE, 0.3, 5000)
    rec = cv2.FaceRecognizerSF.create(model(*RECOGNIZER), "")
    os.makedirs(CROPS, exist_ok=True)
    print(f"Looking for faces in {len(todo)} photos (videos and duplicates are skipped)...", flush=True)
    t0 = time.time()
    workers = max(2, min(6, (os.cpu_count() or 4) - 2))
    for n, (r, img, err) in enumerate(loaded(todo, workers), 1):
        try:
            if err:
                raise err
            h, w = img.shape[:2]
            det.setInputSize((w, h))
            _, found = det.detect(img)
            for f in (found if found is not None else []):
                if min(f[2], f[3]) < MIN_FACE:
                    continue
                crop = rec.alignCrop(img, f)
                v = rec.feature(crop).flatten()
                v = v / (np.linalg.norm(v) or 1)
                i = len(meta["faces"])
                ok, jpg = cv2.imencode(".jpg", crop, [cv2.IMWRITE_JPEG_QUALITY, 85])
                with open(os.path.join(CROPS, f"{i}.jpg"), "wb") as out:  # open() handles any folder name
                    out.write(jpg.tobytes())
                meta["faces"].append({"file": r["id"], "box": [int(x) for x in f[:4]], "score": round(float(f[14]), 3)})
                embs.append(v.astype(np.float32))
        except Exception as e:  # an unreadable photo should not stop the rest
            print(f"  skipped {r['name']}: {str(e)[:120]}", flush=True)
        meta["done"].append(r["id"])
        if n % 10 == 0 or n == len(todo):
            print(f"PROGRESS {n} {len(todo)}", flush=True)
        if n % 200 == 0 or n == len(todo):  # save as we go, so stopping halfway keeps the work
            os.makedirs(FACES, exist_ok=True)
            np.save(emb_path, np.array(embs, dtype=np.float32).reshape(-1, 128))
            save(os.path.join(FACES, "faces.json"), meta)
    print(f"Found {len(meta['faces'])} faces in {time.time() - t0:.0f}s.", flush=True)
    return meta, np.array(embs, dtype=np.float32).reshape(-1, 128)


def unit(v):
    return v / (np.linalg.norm(v, axis=-1, keepdims=True) + 1e-9)


def group(E, quality):
    """Greedy grouping by each group's average face, best faces first, then a clean-up pass and merges."""
    if not len(E):
        return []
    order = np.argsort(-quality)
    members, sums = [], []
    for i in order:
        if sums:
            sims = unit(np.array(sums)) @ E[i]
            j = int(np.argmax(sims))
            if sims[j] >= JOIN:
                members[j].append(i); sums[j] = sums[j] + E[i]
                continue
        members.append([i]); sums.append(E[i].copy())
    for _ in range(2):  # reassign every face to its closest average now that the averages have settled
        C = unit(np.array(sums))
        sims = E @ C.T
        best = sims.argmax(1)
        members = [[] for _ in C]
        for i, j in enumerate(best):
            if sims[i, j] >= JOIN:
                members[j].append(i)
            else:
                members.append([i])
        members = [m for m in members if m]
        sums = [E[m].sum(0) for m in members]
    merged = True
    while merged and len(members) > 1:  # join groups that are clearly the same person
        merged = False
        C = unit(np.array(sums))
        S = C @ C.T
        np.fill_diagonal(S, -1)
        a, b = np.unravel_index(np.argmax(S), S.shape)
        if S[a, b] >= MERGE:
            members[a] += members[b]; sums[a] = sums[a] + sums[b]
            del members[b]; del sums[b]
            merged = True
    return members


def build_people(meta, E):
    faces = meta["faces"]
    quality = np.array([f["score"] * min(f["box"][2], f["box"][3]) for f in faces]) if faces else np.zeros(0)
    groups = group(E, quality)
    # Keep what was decided last time. Face numbers never change once found, so a new group that is mostly
    # faces of one earlier person *is* that person: it keeps the name, "not someone I know", and hand merges.
    old = load(PEOPLE, {}).get("people", [])
    owner = {i: k for k, p in enumerate(old) for i in p["faces"]}

    def earlier(m):
        votes = np.bincount([owner[i] for i in m if i in owner], minlength=len(old) or 1)
        return int(votes.argmax()) if old and votes.max() * 2 >= len(m) else None

    joined = {}
    for m in groups:
        k = earlier(m)
        joined.setdefault(("old", k) if k is not None else ("new", len(joined)), []).extend(m)
    groups = list(joined.values())
    named = [(p, np.array(p["center"], dtype=np.float32)) for p in old if (p.get("name") or p.get("hidden")) and p.get("center")]
    people, used = [], set()
    for m in sorted(groups, key=len, reverse=True):
        files = sorted({faces[i]["file"] for i in m})
        if len(files) < MIN_PHOTOS:
            continue
        center = unit(E[m].mean(0))
        cover = max(m, key=lambda i: quality[i] * float(E[i] @ center))  # a clear face that looks like the group
        p = {"key": f"p{len(people) + 1}", "name": "", "hidden": False, "faces": [int(i) for i in m],
             "files": files, "cover": int(cover), "center": [round(float(x), 4) for x in center]}
        k = earlier(m)
        if k is not None:  # mostly the same faces as an earlier person
            p["name"], p["hidden"] = old[k].get("name", ""), bool(old[k].get("hidden"))
        elif named:  # otherwise (say the faces were found again from scratch), a named person who looks the same
            sims = [float(c @ center) if j not in used else -1 for j, (_, c) in enumerate(named)]
            j = int(np.argmax(sims))
            if sims[j] >= NAME_KEEP:
                used.add(j)
                p["name"], p["hidden"] = named[j][0].get("name", ""), bool(named[j][0].get("hidden"))
        people.append(p)
    with_faces = len({f["file"] for f in faces})
    shown = sum(len(p["faces"]) for p in people)
    save(PEOPLE, {"people": people, "faces": len(faces), "photos_with_faces": with_faces, "ungrouped_faces": len(faces) - shown,
                  "checked": len(meta["done"]), "updated": int(time.time())})
    print(f"{len(people)} people found in {with_faces} photos with faces "
          f"({len(faces) - shown} faces seen fewer than {MIN_PHOTOS} times are left out).", flush=True)
    print("Name them in the dashboard (People), then build the folders again to get People/<name> folders.", flush=True)


if __name__ == "__main__":
    if "--regroup" in sys.argv:
        meta = load(os.path.join(FACES, "faces.json"), {"done": [], "faces": []})
        p = os.path.join(FACES, "emb.npy")
        E = np.load(p) if os.path.exists(p) and meta["faces"] else np.zeros((0, 128), np.float32)
    else:
        meta, E = find_faces()
    build_people(meta, E)
