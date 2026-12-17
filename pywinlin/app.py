"""pyWinLin web server: a WinSCP-like file transfer GUI between a browser and this server."""
from __future__ import annotations

import hashlib
import hmac
import html
import logging
import os
import secrets
import time
from datetime import timedelta
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

from flask import Flask, Response, abort, jsonify, redirect, request, send_file, session
from werkzeug.exceptions import ClientDisconnected, HTTPException

from .fsops import Denied, OffsetMismatch, Space, default_roots, zip_stream
from .gui_presence import Presence, clean_name

APP = "pyWinLin"
#: The browser sends files in pieces of this size (one HTTP request each).
CHUNK = 16 * 1024 * 1024
STATIC = Path(__file__).parent / "static"

LOGIN_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>pyWinLin · sign in</title>
<link rel="stylesheet" href="/static/style.css"></head>
<body class="login"><form method="post" action="/login" class="card">
<h1>pyWinLin</h1><p class="subtle">File transfer · {host}</p>
<label>Your name<input name="name" value="{name}" maxlength="40" autofocus required
 placeholder="shown to the others on pyWinLin"></label>
{pw}{error}<button class="btn primary" type="submit">Sign in</button></form></body></html>"""
PW_FIELD = '<label>Password<input type="password" name="password" required></label>'


def _secret_key(password_hash: str) -> bytes:
    """Stable across restarts (so sign-ins survive), different for every password."""
    d = Path.home() / ".config" / "pyWinLin"
    try:
        d.mkdir(parents=True, exist_ok=True)
        f = d / "secret_key"
        if not f.exists():
            fd = os.open(str(f), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as fh:
                fh.write(secrets.token_hex(32))
        base = f.read_text().strip().encode()
    except OSError:
        base = secrets.token_bytes(32)
    return hmac.new(base, password_hash.encode(), hashlib.sha256).digest()


def create_app(port: Optional[int] = None, roots=None, password_hash: Optional[str] = None) -> Flask:
    app = Flask(__name__, static_folder=str(STATIC), static_url_path="/static")
    space = Space(roots or default_roots())
    if password_hash is None:
        password_hash = os.environ.get("PYWINLIN_PASSWORD_HASH", "")
    password_hash = password_hash.strip().lower()
    presence = Presence(str(port or "pywinlin"), APP)
    fails = {}  # ip -> recent failed sign-in times: 5 wrong in 10 min locks that address for 10 min
    app.config.update(SECRET_KEY=_secret_key(password_hash), SESSION_COOKIE_NAME=f"pywinlin_{port or 0}",
                      SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_HTTPONLY=True,
                      PERMANENT_SESSION_LIFETIME=timedelta(days=14), MAX_CONTENT_LENGTH=CHUNK + (1 << 20),
                      SEND_FILE_MAX_AGE_DEFAULT=0)
    app.config["SPACE"] = space

    # ------------------------------------------------------------------ guards
    @app.before_request
    def same_origin():
        if request.method in ("POST", "PUT", "DELETE"):
            origin = request.headers.get("Origin")
            if request.headers.get("Sec-Fetch-Site") == "cross-site" or (
                    origin and urlparse(origin).netloc != request.host):
                abort(403)

    @app.before_request
    def signed_in():
        if request.endpoint in ("login", "static"):
            return None
        if session.get("ok") and session.get("pw") == password_hash[:12]:
            presence.beat(session["sid"], session["name"], "")
            return None
        if request.path.startswith("/api/"):
            return jsonify(error="Sign in first."), 401
        return redirect("/login")

    @app.route("/login", methods=["GET", "POST"])
    def login():
        host = html.escape(request.host.split(":")[0])
        pw = PW_FIELD if password_hash else ""
        if request.method == "GET":
            return LOGIN_PAGE.format(host=host, name="", pw=pw, error="")
        ip = request.remote_addr or "?"
        now = time.time()
        recent = [t for t in fails.get(ip, []) if now - t < 600]
        fails[ip] = recent
        if len(recent) >= 5:
            return LOGIN_PAGE.format(host=host, name="", pw=pw, error='<p class="err">Too many wrong passwords '
                                     'from this computer; try again in 10 minutes.</p>'), 429
        name = clean_name(request.form.get("name", ""))
        if not name:
            return LOGIN_PAGE.format(host=host, name="", pw=pw,
                                     error='<p class="err">Please type your name.</p>'), 400
        typed = hashlib.sha256(request.form.get("password", "").encode()).hexdigest()
        if not password_hash or hmac.compare_digest(typed, password_hash):
            session.clear()
            session.permanent = True
            session.update(ok=True, name=name, sid=secrets.token_hex(8), pw=password_hash[:12])
            presence.beat(session["sid"], name)
            return redirect("/")
        recent.append(now)
        time.sleep(1)  # slows guessing; the server is threaded
        return LOGIN_PAGE.format(host=host, name=html.escape(name), pw=pw,
                                 error='<p class="err">Wrong password.</p>'), 401

    @app.post("/logout")
    def logout():
        if session.get("sid"):
            presence.leave(session["sid"])
        session.clear()
        return redirect("/login")

    # ------------------------------------------------------------------ errors
    def err(status, msg, **extra):
        return jsonify(error=msg, **extra), status

    @app.errorhandler(Denied)
    def _denied(e):
        return err(403, str(e))

    @app.errorhandler(PermissionError)
    def _perm(e):
        return err(403, f"permission denied: {e.filename or e}")

    @app.errorhandler(FileNotFoundError)
    def _nf(e):
        return err(404, f"not found: {e.filename or e}")

    @app.errorhandler(FileExistsError)
    def _exists(e):
        return err(409, str(e) if not e.filename else f"already exists: {e.filename}")

    @app.errorhandler(OffsetMismatch)
    def _offset(e):
        return err(409, str(e), have=e.have)

    @app.errorhandler(NotADirectoryError)
    def _notdir(e):
        return err(400, f"not a folder: {e.filename or e}")

    @app.errorhandler(IsADirectoryError)
    def _isdir(e):
        return err(400, f"is a folder: {e.filename or e}")

    @app.errorhandler(ValueError)
    def _value(e):
        return err(400, str(e))

    @app.errorhandler(OSError)
    def _os(e):
        return err(500, f"{e.strerror or e}: {e.filename or ''}".strip(": "))

    @app.errorhandler(HTTPException)
    def _http(e):
        if request.path.startswith("/api/"):
            return err(e.code or 500, e.description or e.name)
        return e

    def body() -> dict:
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            raise ValueError("expected a JSON object")
        return data

    def num(v, name, cast=int):
        try:
            return cast(v)
        except (TypeError, ValueError):
            raise ValueError(f"{name} must be a number")

    # ------------------------------------------------------------------ pages
    @app.get("/")
    def index():
        version = int(max(p.stat().st_mtime for p in STATIC.glob("*.*")))
        page = (STATIC / "index.html").read_text(encoding="utf-8")
        return page.replace("__V__", str(version)).replace("__ME__", html.escape(session.get("name", "")))

    @app.get("/api/info")
    def info():
        return jsonify(me=session.get("name"), roots=space.roots_info(), chunk=CHUNK,
                       home=str(Path.home()), host=request.host.split(":")[0],
                       people=[{k: r[k] for k in ("user", "since", "tabs")} for r in presence.online()])

    @app.get("/api/list")
    def listing():
        return jsonify(space.listing(request.args.get("path") or space.roots[0]))

    @app.get("/api/tree")
    def tree():
        return jsonify(space.tree(request.args.get("path", "")))

    @app.get("/api/usage")
    def usage():
        return jsonify(space.usage(request.args.get("path", "")))

    @app.post("/api/mkdir")
    def mkdir():
        d = body()
        if d.get("rel"):
            return jsonify(path=space.mkdirs_rel(d.get("parent", ""), d["rel"]))
        return jsonify(path=space.mkdir(d.get("parent", ""), d.get("name", "")))

    @app.post("/api/rename")
    def rename():
        d = body()
        return jsonify(path=space.rename(d.get("path", ""), d.get("name", "")))

    @app.post("/api/move")
    def move():
        d = body()
        return jsonify(moved=space.move(list(d.get("paths") or []), d.get("dest", "")))

    @app.post("/api/delete")
    def delete():
        d = body()
        return jsonify(deleted=space.delete(list(d.get("paths") or [])))

    # ------------------------------------------------------------------ uploads (chunked, resumable)
    @app.post("/api/upload/init")
    def upload_init():
        d = body()
        mtime = d.get("mtime")
        return jsonify(space.upload_init(d.get("folder", ""), d.get("rel", ""), num(d.get("size"), "size"),
                                         num(mtime, "mtime", float) if mtime is not None else None,
                                         d.get("policy", "skip_same")))

    @app.get("/api/upload/status")
    def upload_status():
        a = request.args
        return jsonify(have=space.upload_status(a.get("path", ""), num(a.get("size"), "size")))

    @app.put("/api/upload/chunk")
    def upload_chunk():
        a = request.args
        length = request.content_length
        if length is None:
            raise ValueError("Content-Length is needed")
        try:
            have = space.upload_chunk(a.get("path", ""), num(a.get("size"), "size"),
                                      num(a.get("offset"), "offset"), request.stream, length)
        except ClientDisconnected:
            return err(400, "the browser stopped sending")
        return jsonify(have=have)

    @app.post("/api/upload/finish")
    def upload_finish():
        d = body()
        mtime = d.get("mtime")
        return jsonify(space.upload_finish(d.get("path", ""), num(d.get("size"), "size"),
                                           num(mtime, "mtime", float) if mtime else None))

    @app.post("/api/upload/cancel")
    def upload_cancel():
        d = body()
        space.upload_cancel(d.get("path", ""), num(d.get("size"), "size"))
        return jsonify(ok=True)

    # ------------------------------------------------------------------ downloads
    @app.get("/api/download")
    def download():
        p = space.check(request.args.get("path", ""))
        if not os.path.isfile(p):
            raise FileNotFoundError(2, "not a file", p)
        inline = request.args.get("inline") == "1"
        return send_file(p, as_attachment=not inline, download_name=os.path.basename(p), conditional=True,
                         max_age=0)

    @app.route("/api/zip", methods=["GET", "POST"])
    def zip_download():
        paths = request.values.getlist("path")
        if not paths:
            raise ValueError("nothing to download")
        checked = [space.check(p) for p in paths]
        for p in checked:
            if not os.path.exists(p):
                raise FileNotFoundError(2, "not found", p)
        name = request.values.get("name") or (os.path.basename(checked[0]) if len(checked) == 1 else "files")
        name = "".join(c for c in name if c not in '\\/:*?"<>|\x00')[:120] or "files"
        resp = Response((b for b in zip_stream(space, checked) if b), mimetype="application/zip",
                        direct_passthrough=True)
        from urllib.parse import quote
        resp.headers["Content-Disposition"] = (f"attachment; filename=\"{quote(name)}.zip\"; "
                                               f"filename*=UTF-8''{quote(name)}.zip")
        resp.headers["Cache-Control"] = "no-store"
        return resp

    return app


class _QuietChunks(logging.Filter):
    """Keep the console readable: one log line per 16 MB piece of an upload is noise."""

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        return not any(s in msg for s in ("/api/upload/chunk", "/api/upload/status", "/api/info"))


def serve(host: str, port: int, roots=None) -> None:
    from werkzeug.serving import run_simple

    logging.getLogger("werkzeug").addFilter(_QuietChunks())
    app = create_app(port, roots)
    space = app.config["SPACE"]
    print(f"pyWinLin: roots {', '.join(space.roots)}", flush=True)
    if not os.environ.get("PYWINLIN_PASSWORD_HASH"):
        print("pyWinLin: no password (open to anyone who can reach this address)", flush=True)
    run_simple(host, port, app, threaded=True, use_reloader=False, use_debugger=False)
