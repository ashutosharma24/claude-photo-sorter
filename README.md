# Claude photo sorter

Point Claude at your camera roll. It looks at every photo and video, sorts them into folders, finds your duplicates, and you watch it happen on a live dashboard on your own laptop.

![The dashboard sorting a camera roll](docs/preview.gif)

<sub>The demo above uses drawn placeholder images, not real photos.</sub>

- **Sorts photos and videos** into folders like Selfies, Food, Travel, Screenshots, Talking heads and Screen recordings. Use the standard folders or make your own.
- **Finds duplicates**: identical copies, burst shots and re-saved screenshots go to a `_Review` folder, with a list of which copy was kept.
- **Never touches your originals.** It only reads them and makes sorted copies. On a Mac the copies take no extra space.
- **Runs on your computer.** Your photos are not uploaded anywhere.

## Start here (no coding needed)

You need a Mac or a Windows PC, and a Claude plan. Linux works too, with a few less conveniences.

**1. Install Claude Code** from [claude.com/claude-code](https://claude.com/claude-code). Then open a terminal (Mac: press `⌘ Space`, type *Terminal*, press Enter. Windows: press the Windows key, type *PowerShell*, press Enter), type `claude` and press Enter.

**2. Paste this to Claude:**

```
Set up and open https://github.com/kairothq/claude-photo-sorter
```

Claude downloads it, sets it up and opens the dashboard in your browser.

**3. In the dashboard:**

1. **Choose folder**: pick the folder with your photos (a Google Photos or Apple Photos export, or any folder).
2. Pick where the sorted copies should go. The default is right next to your photos.
3. Press **Start sorting**.

It shows how long it usually takes, then sorts on its own while you watch every photo fly into its folder. About 4 minutes for 1,000 photos.

<details>
<summary>Don't have your photos on your computer yet?</summary>

- **Google Photos:** go to [takeout.google.com](https://takeout.google.com), select only Google Photos, download, and unzip everything into one folder.
- **iPhone or Apple Photos:** in Photos on your Mac, select all, then File > Export > Export Unmodified Originals, into a new folder.
</details>

## Using it again

The dashboard lives at **http://127.0.0.1:8765** while it's running. To open it again later, either:

- double-click **Open Photo Sorter.command** (Mac) or **Open Photo Sorter.cmd** (Windows) in the `claude-photo-sorter` folder (it's in your home folder), or
- tell Claude "open my photo sorter".

Press **New sort** to sort a different folder, or send the copies somewhere else.

## The dashboard

| | |
|---|---|
| **Sort with Claude** | Before sorting: asks for anything missing, then starts. After sorting: replays the animation (good for screen recording). Add `?d=20` to the address for a slower take. |
| **New sort** | Pick a new photos folder and a new place for the copies. |
| **Advanced** (in the setup card) | See the folders that will be made, remove any, or press **+** to add your own. Choose Claude or Jev. Try 200 photos first. |
| **Click a folder** | Browse everything in it. Click a photo to see it full size, flip with the arrow keys, and **Move to** another folder if it's wrong. |
| **Edit folders** | Rename folders and describe what goes in each. |
| **People** | Optional. Finds faces and groups each person's photos (see below). Name them, then **Make People folders**. |
| **Open sorted folder** | Opens the result in Finder (or File Explorer on Windows). |
| ☀ / ☾ | Light or dark. |

Want a look without your own photos? Run `./start.sh --demo`.

## How it works

1. **Scan**: makes a small preview of every file and a fingerprint to spot copies. Your originals are only read.
2. **Duplicates**: compares fingerprints, plus a pixel check for screenshots so similar app screens aren't mistaken for copies.
3. **Labels**: runs Claude Code in the background (`claude -p`), four at a time, each looking at about 90 previews and picking a folder for each. This uses your Claude plan and needs no API key.
4. **Folders**: copies each file into its folder, and duplicates into `_Review/duplicates`. Writes `sorted.csv` and `duplicates.csv`.

### Claude or Jev?

| | Claude (default) | Jev (Advanced, optional) |
|---|---|---|
| What | Claude Code reads contact sheets of 30 previews | [TypeSafe's](https://typesafe.ai) Jev 1.14 image model, one question per file |
| Cost | Included in your Claude plan | Billed per file, about 980 tokens each. Shows an estimate and asks first |
| Speed | About a minute per 1,000 files | About 75 seconds per 1,000 files |
| Setup | Nothing | Put `JEV_KEY=your-key` in a `.env` file in this folder |

### Group by people (optional)

Tick **Also group photos by people** under **Advanced**, or press **People** after sorting. It finds the faces in your photos and puts each person's photos together. You type a name for each person (or mark them "Not someone I know"), merge any person who was split in two, and press **Make People folders** to get `People/<name>` folders next to the others. A photo with three named people is copied into all three.

- It runs only on your computer, with OpenCV's [YuNet](https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet) (MIT) and [SFace](https://github.com/opencv/opencv_zoo/tree/main/models/face_recognition_sface) (Apache 2.0) models, about 40 MB, downloaded once into `models/` and checked against a fixed checksum. Claude never sees the faces.
- Grouping errs on the strict side: on the public LFW face set it put no wrong person and no stranger into a group, and kept 98% of each person's photos together. Real camera rolls are harder (babies growing up, side views, sunglasses), so expect to merge a few groups by hand.
- Only people in 3 or more photos are shown. Videos and duplicates are skipped.
- Only named people get a folder. Leave a group's name empty and no folder is made for it.
- On its own: `.venv/bin/python scripts/faces.py` (`--regroup` groups again without looking at the photos again).

### Make reels (optional, needs ffmpeg)

Press **Reels** after sorting, then **Choose reels**. It lists the reels your photos can make, and you tick the ones you want. Nothing is made until you press **Make**. They are short vertical videos (1080x1920, 9:16) for Instagram, TikTok or Shorts, saved into `Reels/` inside the sorted folder:

- The choices: **Highlights** from the whole library, each person you named under **People**, each day of a trip (busy days, split into separate trips where there's a gap), and each big folder. Screenshots, documents and memes are left out.
- Claude looks at a contact sheet of the best candidates for each reel, picks 10 to 16 shots in a good order, and writes a title and a caption with hashtags (a **Copy caption** button sits under each reel). You can add a note such as "calm and cinematic, no selfies", and Claude follows it. Untick the Claude option and it picks the sharpest shots spread over time instead.
- Photos get a slow zoom and are cropped around the faces in them; videos give a 3 second clip; shots cross-fade, and the title shows over the first one.
- Reels are silent on purpose: add a song in Instagram or TikTok, where the music is licensed for you.
- Reels you already have are kept. Making the same reel again replaces it, and **Delete** removes one. About a minute per reel on a laptop.
- On its own: `.venv/bin/python scripts/reels.py --plan` lists the choices, then `scripts/reels.py --only highlights,day:2021-07-24 --note "..."` makes them (`--no-claude` to skip Claude).

## Privacy

- The dashboard only listens on `127.0.0.1`, so nothing else on your network can reach it.
- Previews, labels and the file list stay in `dashboard/data/` and `work/`, which are never committed.
- Face grouping is off unless you turn it on. Face fingerprints are biometric data: they stay in `work/faces/` and `dashboard/data/` on your computer and are deleted when you sort a different folder.
- Reels: Claude sees a contact sheet of small previews, like when sorting, and is told not to guess who anyone is.
- With Claude, the small previews are read by Claude Code the same way as anything else you share with it. With Jev, a 280px preview of each file goes to TypeSafe's API. Originals never leave your computer.

## Running it by hand

```bash
./setup.sh          # once: Python packages into .venv/
./start.sh          # opens http://127.0.0.1:8765
```

On Windows, in PowerShell (or just double-click **Open Photo Sorter.cmd**, which sets up on first run):

```powershell
powershell -ExecutionPolicy Bypass -File .\setup.ps1     # once
powershell -ExecutionPolicy Bypass -File .\start.ps1     # opens http://127.0.0.1:8765  (add -Demo for the demo)
```

Every step is also a script in `scripts/` (`scan.py`, `dupes.py`, `label_claude.py`, `label_jev.py`, `apply.py`). Agents read `CLAUDE.md` (or `AGENTS.md`) for the full playbook. Needs Python 3.9+, and ffmpeg for video previews (`brew install ffmpeg` on a Mac, `winget install Gyan.FFmpeg` on Windows).

## License

MIT
