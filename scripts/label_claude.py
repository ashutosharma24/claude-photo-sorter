"""Label every file with Claude Code running headless in the background.

  python scripts/label_claude.py            # all batches (resumes where it stopped)
  python scripts/label_claude.py --only 1   # just the first batch, to test

Uses the `claude` command you already have (your Claude plan, no API key).
Contact sheets of 30 previews are grouped 3 per batch (about 90 files) and up to 4
batches run at once. Each batch's answer is saved to work/labels/claude_NN.json,
so the dashboard can show progress and fly those photos into their folders.
"""
import glob, json, os, re, shutil, subprocess, sys, threading, time
from concurrent.futures import ThreadPoolExecutor, as_completed

sys.path.insert(0, os.path.dirname(__file__))
from common import DATA, LABELS, WORK, categories, find_claude, load, save

SHEETS_PER_BATCH = 3
WORKERS = int(os.environ.get("CLAUDE_WORKERS", 4))
MODEL = os.environ.get("CLAUDE_MODEL", "sonnet")

claude = find_claude()
if not claude:
    sys.exit("The `claude` command was not found. Install Claude Code from claude.com/claude-code, "
             "or label with Jev under Advanced.")

sheet_dir = os.path.join(WORK, "sheets")
if not glob.glob(os.path.join(sheet_dir, "sheet_*.jpg")):
    subprocess.run([sys.executable, os.path.join(os.path.dirname(__file__), "sheets.py")], check=True)
def sheet_no(path):
    return int(re.search(r"sheet_(\d+)", path).group(1))


# by number: sorted as text, sheet_100 would come right after sheet_10
sheets = sorted(glob.glob(os.path.join(sheet_dir, "sheet_*.jpg")), key=sheet_no)
inv = load(os.path.join(DATA, "inventory.json"))
cats = categories()
os.makedirs(LABELS, exist_ok=True)

folders = "\n".join(f"- {c['key']} ({c['kind']}): {c['rule']}" for c in cats)


def ids_in(batch):
    return [str(r["id"]) for s in batch for r in inv[sheet_no(s) * 30:(sheet_no(s) + 1) * 30]]


def labelled_now():
    """Every id with a label already, from any earlier run: those files are never asked again."""
    have = set()
    for f in glob.glob(os.path.join(LABELS, "*.json")):
        have |= set(load(f, {}))
    return have


already = labelled_now()
# only sheets that still have files without a label: running again (Try again) never redoes finished work
todo = [s for s in sheets if not set(ids_in([s])) <= already]
batches = [todo[i:i + SHEETS_PER_BATCH] for i in range(0, len(todo), SHEETS_PER_BATCH)]
if "--only" in sys.argv:
    batches = batches[:int(sys.argv[sys.argv.index("--only") + 1])]


SIGNED_OUT = re.compile(r"Failed to authenticate|Invalid API key|Please run /login|Not logged in|token has expired", re.I)
signed_out = threading.Event()  # one login error stops every batch: retrying cannot fix it


class SignedOut(Exception):
    pass


def run(n, batch):
    out = os.path.join(LABELS, f"claude_s{sheet_no(batch[0]):03d}.json")  # named by sheet, never clashes with older files
    want = ids_in(batch)
    if set(want) <= already:
        return n, len(want), 0.0, "cached"
    got = load(out, {})  # keep whatever an earlier run saved here, even for other sheets
    if signed_out.is_set():
        raise SignedOut()
    prompt = (
        "You sort a camera roll into folders. These are the folders, as key (kind): what goes in it\n"
        f"{folders}\n\n"
        "Use the Read tool to look at each of these contact sheet images:\n" + "\n".join(batch) + "\n\n"
        "Each sheet shows up to 30 square previews, each tagged in yellow with a number (its id). "
        "A tag with VIDEO is a video and must get a (video) folder. Every other tile is a photo and must get a "
        "(photo) folder. PNG usually means a screenshot. Give every id you see exactly one folder key from the list.\n\n"
        "Reply with only a JSON object mapping id to folder key, like {\"12\": \"food\", \"13\": \"selfies\"}. No other text.")
    t0, why = time.time(), ""
    for attempt in range(4):  # Claude sometimes answers early (busy, rate limit): wait and ask again
        if attempt:
            time.sleep(8 * attempt)
        try:
            r = subprocess.run([claude, "-p", "--model", MODEL, "--allowedTools", "Read", "--strict-mcp-config",
                                "--setting-sources", "project", "--no-session-persistence", "--output-format", "json"],
                               cwd=WORK, input=prompt, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=900)
        except subprocess.TimeoutExpired:
            why = "took longer than 15 minutes"
            continue
        try:
            res = json.loads(r.stdout)
        except ValueError:
            res = {"result": r.stdout or r.stderr}
        text = str(res.get("result", ""))
        m = re.search(r"\{[^{}]*\}", text, re.S)
        try:
            labels = {str(k): v for k, v in json.loads(m.group(0)).items() if str(k) in want} if m else {}
        except ValueError:
            labels = {}
        if labels:  # keep every good answer, even a partial one: the next run only asks for the rest
            got.update(labels)
            save(out, got)
        done_here = sum(1 for k in want if k in got or k in already)
        if done_here >= 0.9 * len(want):
            labels = [k for k in want if k in got]
            return n, len(labels), res.get("total_cost_usd", 0) or 0, f"{time.time() - t0:.0f}s" + (f", try {attempt + 1}" if attempt else "")
        why = " ".join(text.split())[:160] or (r.stderr or "").strip()[:160] or "empty answer"
        if SIGNED_OUT.search(why):
            signed_out.set()
            raise SignedOut(why)
        if signed_out.is_set():
            raise SignedOut()
        with open(os.path.join(WORK, f"claude_failed_{n:02d}.txt"), "w", encoding="utf-8") as f:  # keep the raw answer for debugging
            f.write(r.stdout or r.stderr or "")
        print(f"  batch {n + 1}: try {attempt + 1} gave no usable labels ({why}), retrying", flush=True)
    raise RuntimeError(f"batch {n + 1} failed after 4 tries: {why}")


if already:
    print(f"{len(already & {str(r['id']) for r in inv})} files already have labels from an earlier run and are skipped.", flush=True)
print(f"Claude is labelling {sum(len(ids_in(b)) for b in batches)} files in {len(batches)} batches ({WORKERS} at a time, model {MODEL})...", flush=True)
t0, done, cost, failed = time.time(), 0, 0.0, []
with ThreadPoolExecutor(WORKERS) as ex:
    futs = [ex.submit(run, n, b) for n, b in enumerate(batches)]
    for f in as_completed(futs):
        try:
            n, k, c, how = f.result()
            done += 1
            cost += c
            print(f"PROGRESS {done} {len(batches)}", flush=True)
            print(f"  batch {done}/{len(batches)} done: {k} files ({how})", flush=True)
        except SignedOut as e:
            failed.append("signed out")
            if str(e) and "signed out" not in failed[:-1]:  # explain once; the other batches stop quietly
                print(f"  Claude Code is signed out ({e}).", flush=True)
                print("  Sign in again: run `claude auth login` (or `claude`, then /login) in a terminal, "
                      "then press Start sorting again. Finished batches are kept.", flush=True)
        except Exception as e:
            failed.append(str(e))
            print(f"  {e}", flush=True)

labelled = set()
for f in glob.glob(os.path.join(LABELS, "*.json")):
    labelled |= set(load(f, {}))
missing = len(inv) - len(labelled & {str(r["id"]) for r in inv})
print(f"Done in {time.time() - t0:.0f}s: {len(inv) - missing} labelled, {missing} missing"
      + (f", {len(failed)} batches failed (run again to retry)" if failed else ""), flush=True)
sys.exit(1 if failed else 0)
