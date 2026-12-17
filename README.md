# pyWinLin: WinSCP-like file transfer in the browser

Upload and download files **and whole folders** between your Windows desktop (any
browser) and this server (Linux). Nothing needs to be installed on Windows.

```bash
./run 5909 PASSWORD          # then open http://<server>:5909 on the desktop
./run 5909                   # password prompted (not left in the shell history)
./run 5909 PASSWORD --root /data/shared --root ~/projects    # choose the browsable folders
./run                        # this machine only, no password (127.0.0.1:5909, via ssh tunnel)
```

It is registered in the GUI hub as **winlin** (port 5909): `gui start winlin`,
`gui log winlin -f`, and so on. Give it its own password: `gui pass winlin`.

## What it does

| | |
|---|---|
| Browse | breadcrumb path (click it to type a path), back/up, sort, filter, hidden files, places (roots + free space), bookmarks, recent folders |
| Upload | **Upload files**, **Upload folder** (keeps the tree), or **drag & drop** files/folders from Explorer onto the list or onto a folder row. Empty folders are created too. |
| Big files | sent in 16 MB pieces. If the network or the server drops, the browser waits, asks the server how much arrived and **continues from there**. Re-selecting the same file later also resumes. |
| If it exists | *skip if identical* (same size + date: handy to continue a big folder upload), *overwrite*, *skip*, *keep both* |
| Download | one file: a plain download (the browser can resume it). Several files or a folder: a **zip streamed on the fly** (uncompressed, zip64, any size; no temporary file on the server). |
| Download to folder… | Chrome/Edge on a secure origin only (see below): saves a server folder into a local folder, tree kept, no zip. |
| Manage | new folder, rename (F2), move (dialog, or drag rows onto a folder), delete (Del, confirmed), Σ size of a selection |
| Transfers | queue with per-file progress, total speed and time left, parallel 1-6, pause/resume, cancel, retry failed |
| Who is on | the GUI-hub sign-in (your name + password) and 👥 *On now* (`$GUIHUB_PRESENCE/5909.json`) |

File dates are kept on upload (the server file gets the Windows file's modification time).

### "Download to folder…" (optional)

Browsers allow writing into a local folder only on HTTPS or localhost. To use it over
plain http from Edge/Chrome: open `edge://flags/#unsafely-treat-insecure-origin-as-secure`
(Chrome: `chrome://flags/...`), add `http://<server>:5909`, and restart the browser.
Without it, folders download as a zip.

## Safety

* Only the roots are reachable: `--root`, else `$PYWINLIN_ROOTS` (colon-separated), else
  your home. Per-machine defaults (`PYWINLIN_ROOTS`, `PYWINLIN_PYTHON`) can be
  put in an untracked `run.local` next to `run`; it is sourced on start. `..` cannot escape them. Symlinks inside a root are
  followed, as in a shell.
* Never shown or touched: `.ssh`, `.gnupg`, `.aws`, `.netrc`, `.config/guihub`,
  `.config/pyWinLin`, `.local/state/guihub`.
* The app runs as you and can read, overwrite and delete your files, so **use a password
  of its own** that only you know. Do not reuse the shared hub password. Five wrong
  passwords lock that address for 10 minutes. Only the password's SHA-256 reaches the app.
* Mutating requests must come from the page itself (same-origin check).
* Unfinished uploads are hidden files `.<name>.<size>.winlin-part` next to the target. A
  cancelled upload removes its part file. An abandoned one stays until it is resumed or deleted.

## Layout

```
run                     launcher (guihub contract: ./run PORT PASSWORD [--ask ignored])
pywinlin/app.py         Flask server, sign-in, JSON API
pywinlin/fsops.py       roots and deny list, listing, chunked uploads, zip streaming
pywinlin/gui_presence.py  shared sign-in/presence helper
pywinlin/static/        index.html, app.js, style.css (no build step, no CDN)
tests/test_app.py       python -m pytest tests
```
