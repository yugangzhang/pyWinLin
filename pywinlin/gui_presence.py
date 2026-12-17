"""Who is on a web GUI: sign in with your name, see who else is on it.

The convention shared by the GUIs started from a GUI hub (guihub):

* The sign-in asks for **your name** and the password.
* Each GUI writes who is on it to ``$GUIHUB_PRESENCE/<port>.json`` (default
  ``~/.local/state/guihub/presence``; the hub sets the variable for every GUI
  it starts): a JSON list of rows ``{"user", "label", "gui", "app", "since",
  "seen", "page"}`` (pyCLEAR's presence format; times are epoch seconds,
  ``gui`` is the port as a string). It is rewritten at most every
  :data:`WRITE_S` seconds; a row not seen for :data:`STALE_S` has left.
* The GUI shows "👥 On now" from its own file; the hub (port 5999) reads every
  file and shows the names beside each GUI.

Copy this file into a GUI (do not import it across repositories). The core
needs only the standard library; the Streamlit helpers at the bottom import
streamlit when called. Nothing here may stop a page: a folder that cannot be
written is skipped. Python 3.9.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional

#: Gone after this long without a sign of life (the sidebar beats every minute).
STALE_S = 5 * 60.0
#: A GUI rewrites its presence file at most this often.
WRITE_S = 10.0
ENV = "GUIHUB_PRESENCE"


def folder() -> Path:
    return Path(os.environ.get(ENV) or Path.home() / ".local" / "state" / "guihub" / "presence")


def clean_name(name: str) -> str:
    """A name as typed: no control characters, single spaces, at most 40 characters."""
    name = re.sub(r"\s+", " ", str(name or ""))          # tabs and newlines are spaces
    return re.sub(r"[\x00-\x1f\x7f]", "", name).strip()[:40]


def ago(seconds: float) -> str:
    s = max(0, int(seconds))
    if s < 60:
        return "now"
    if s < 3600:
        return f"{s // 60} min"
    return f"{s // 3600} h {s % 3600 // 60:02d} min"


class Presence:
    """The browsers signed in to one GUI (its port), kept in memory, written to a file."""

    def __init__(self, gui: str, app: str = "", where: Optional[Path] = None):
        self.gui, self.app = str(gui), str(app)
        self.folder = Path(where) if where else folder()
        self.rows: Dict[str, dict] = {}
        self.written = 0.0
        self._lock = threading.Lock()

    @property
    def file(self) -> Path:
        return self.folder / f"{self.gui}.json"

    def beat(self, key: str, user: str, page: str = "", now: Optional[float] = None) -> None:
        """A sign of life from one browser (*key*: its sign-in)."""
        now = time.time() if now is None else now
        user = clean_name(user)
        with self._lock:
            row = self.rows.get(key)
            new = row is None or row["user"] != user
            if new:
                row = self.rows[key] = {"user": user, "label": user, "gui": self.gui, "app": self.app,
                                        "since": now, "seen": now, "page": page or ""}
            row["seen"] = now
            if page and row["page"] != page:
                row["page"], new = page, True
            if new or now - self.written >= WRITE_S:
                self._write(now)

    def leave(self, key: str) -> None:
        with self._lock:
            if self.rows.pop(key, None) is not None:
                self._write(time.time())

    def _write(self, now: float) -> None:
        self.rows = {k: r for k, r in self.rows.items() if now - r["seen"] <= STALE_S}
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            part = self.file.with_name(f".{self.file.name}.{os.getpid()}.part")
            part.write_text(json.dumps(list(self.rows.values())), encoding="utf-8")
            os.replace(part, self.file)
            self.written = now
        except OSError:
            pass

    def online(self, now: Optional[float] = None) -> List[dict]:
        """Who is on this GUI: one row per name (``tabs`` = how many browsers), first comer first."""
        now = time.time() if now is None else now
        with self._lock:
            rows = [dict(r) for r in self.rows.values() if now - r["seen"] <= STALE_S]
        return merge(rows)


def merge(rows: List[dict]) -> List[dict]:
    by: Dict[tuple, dict] = {}
    for r in rows:
        k = (r.get("user"), r.get("gui"))
        m = by.get(k)
        if m is None:
            by[k] = dict(r, tabs=1)
            continue
        m["tabs"] += 1
        m["since"] = min(m["since"], r["since"])
        if r["seen"] > m["seen"]:
            m["seen"], m["page"] = r["seen"], r.get("page", "")
    return sorted(by.values(), key=lambda r: r["since"])


def read_all(where: Optional[Path] = None, now: Optional[float] = None) -> Dict[str, List[dict]]:
    """Every GUI's people, by port (what the hub shows). Stale rows are dropped."""
    now = time.time() if now is None else now
    out: Dict[str, List[dict]] = {}
    try:
        files = sorted(Path(where or folder()).glob("*.json"))
    except OSError:
        return out
    for f in files:
        try:
            rows = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        fresh = [r for r in rows if isinstance(r, dict) and now - float(r.get("seen", 0)) <= STALE_S]
        if fresh:
            out[f.stem] = merge(fresh)
    return out


# --------------------------------------------------------------------------- remembered sign-ins
# A sign-in survives a page reload through a cookie ``gp_<port>`` holding a
# random token; this side keeps only the token's hash, the name, and a tag of
# the password it rests on, so changing the GUI's password ends every sign-in.
# Unused for TTL_S, a token is forgotten.

TTL_S = 14 * 24 * 3600.0


def _signins_file(gui: str) -> Path:
    return folder().parent / "signins" / f"{gui}.json"


def _tag(password: str) -> str:
    return hashlib.sha256(("gp:" + (password or "")).encode()).hexdigest()[:16]


_FILE_LOCK = threading.Lock()


def _rw(gui: str, change: Callable[[dict], Optional[str]]) -> Optional[str]:
    f = _signins_file(gui)
    with _FILE_LOCK:
        try:
            rows = json.loads(f.read_text())
        except (OSError, ValueError):
            rows = {}
        now = time.time()
        rows = {k: r for k, r in rows.items() if now - r.get("seen", 0) <= TTL_S}
        out = change(rows)
        try:
            f.parent.mkdir(parents=True, exist_ok=True)
            os.chmod(f.parent, 0o700)
            part = f.with_name(f".{f.name}.{os.getpid()}.part")
            fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as fh:
                json.dump(rows, fh)
            os.replace(part, f)
        except OSError:
            pass
        return out


def remember(gui: str, name: str, password: str) -> str:
    """A new token for *name*; the browser keeps it in the cookie."""
    token = secrets.token_urlsafe(24)
    h = hashlib.sha256(token.encode()).hexdigest()

    def add(rows: dict) -> None:
        rows[h] = {"user": clean_name(name), "under": _tag(password), "seen": time.time()}
    _rw(gui, add)
    return token


def recall(gui: str, token: str, password: str) -> Optional[str]:
    """The name a cookie token stands for, if it is still good."""
    if not token:
        return None
    h = hashlib.sha256(token.encode()).hexdigest()

    def get(rows: dict) -> Optional[str]:
        r = rows.get(h)
        if not r or not hmac.compare_digest(r.get("under", ""), _tag(password)):
            rows.pop(h, None)
            return None
        r["seen"] = time.time()
        return r["user"]
    return _rw(gui, get)


def forget(gui: str, token: str) -> None:
    if token:
        _rw(gui, lambda rows: rows.pop(hashlib.sha256(token.encode()).hexdigest(), None) and None)


# --------------------------------------------------------------------------- Streamlit helpers
# A GUI with only a password check uses signin() + who_is_on() as they are.
# A GUI with its own sign-in keeps it, adds the "Your name" field, and calls
# signed_in(name, app, password) after its check; who_is_on() in the sidebar.

NAME, KEY, TOKEN, OUT = "_gp_name", "_gp_key", "_gp_token", "_gp_cookie_out"


def _port() -> str:
    import streamlit as st
    try:
        return str(st.get_option("server.port"))
    except Exception:          # noqa: BLE001 - no server (tests)
        return "gui"


_ONE: Dict[tuple, Presence] = {}
_ONE_LOCK = threading.Lock()


def presence(app: str = "") -> Presence:
    """This server's Presence (one per process, port and app; shared by all its browsers)."""
    k = (_port(), app, str(folder()))
    with _ONE_LOCK:
        if k not in _ONE:
            _ONE[k] = Presence(k[0], app, Path(k[2]))
        return _ONE[k]


def me() -> Optional[str]:
    import streamlit as st
    return st.session_state.get(NAME)


def _key(token: str) -> str:
    """A browser's presence key: from its sign-in token, so a reload is not a second tab."""
    return hashlib.sha256(("key:" + token).encode()).hexdigest()[:16]


def _cookie_name() -> str:
    return f"gp_{_port()}"


def _flush_cookie() -> None:
    """Hand the browser its token (or take it back) once, after a change."""
    import streamlit as st
    import streamlit.components.v1 as components
    if OUT not in st.session_state:
        return
    token = st.session_state.pop(OUT)
    age = int(TTL_S) if token else 0
    components.html(f"<script>window.parent.document.cookie='{_cookie_name()}={token}; Max-Age={age}; "
                    f"Path=/; SameSite=Strict';</script>", height=0)


def signed_in(name: str, app: str = "", password: str = "", page: str = "", keep: bool = True) -> None:
    """Call once the password was accepted: remembers the name (and, with *keep*,
    in a cookie for reloads) and says so in the presence file."""
    import streamlit as st
    st.session_state[NAME] = clean_name(name)
    if keep:
        token = st.session_state[TOKEN] = st.session_state[OUT] = remember(_port(), name, password)
        st.session_state[KEY] = _key(token)
    st.session_state.setdefault(KEY, secrets.token_hex(8))
    presence(app).beat(st.session_state[KEY], st.session_state[NAME], page)


def restore(app: str = "", password: str = "") -> Optional[str]:
    """Signed in again from the cookie after a reload, if it is still good."""
    import streamlit as st
    if me():
        return me()
    try:
        token = str(st.context.cookies.get(_cookie_name(), "") or "")
    except Exception:          # noqa: BLE001 - no browser (tests)
        token = ""
    name = recall(_port(), token, password) if token else None
    if not name:
        return None
    st.session_state[NAME] = name
    st.session_state[TOKEN] = token
    st.session_state[KEY] = _key(token)       # the same presence row as before the reload
    presence(app).beat(st.session_state[KEY], name)
    return name


def sign_out(app: str = "") -> None:
    import streamlit as st
    key = st.session_state.pop(KEY, None)
    forget(_port(), st.session_state.pop(TOKEN, ""))
    st.session_state.pop(NAME, None)
    st.session_state[OUT] = ""
    if key:
        presence(app).leave(key)


def signin(app: str, password: Optional[str], title: str = "", note: str = "") -> str:
    """The sign-in form (your name + password) until it passes; returns the name.
    *password*: the GUI's password; empty or None = open GUI (the name only).
    Stops the page while nobody is signed in."""
    import streamlit as st
    password = password or ""
    if restore(app, password):
        _flush_cookie()
        return me()
    st.markdown(f"### {title or app}")
    if note:
        st.caption(note)
    with st.form("_gp_signin"):
        name = st.text_input("Your name", max_chars=40, placeholder="shown to the others on this GUI")
        word = st.text_input("Password", type="password") if password else ""
        go = st.form_submit_button("Sign in", type="primary")
    if go:
        if not clean_name(name):
            st.error("Please type your name.")
        elif password and not hmac.compare_digest(hashlib.sha256(word.encode()).digest(),
                                                  hashlib.sha256(password.encode()).digest()):
            time.sleep(1.0)
            st.error("Wrong password.")
        else:
            signed_in(name, app, password)
            st.rerun()
    _flush_cookie()
    st.stop()
    return ""


def who_is_on(app: str = "", page: str = "", container=None) -> None:
    """Beat for this browser and show "👥 On now" with a Sign out button
    (call in the sidebar on every page, after the sign-in)."""
    import streamlit as st
    _flush_cookie()
    name, key = me(), st.session_state.get(KEY)
    if not (name and key):
        return
    box = container or st.sidebar

    @st.fragment(run_every=60)
    def _panel() -> None:
        p = presence(app)
        p.beat(key, name, page)
        rows = p.online()
        now = time.time()
        people = " · ".join(
            f"**{_esc(r['user'])}**" + (" (you)" if r["user"] == name else "")
            + f" <span style='opacity:.6'>{ago(now - r['since'])}"
            + (f", {r['tabs']} tabs" if r.get("tabs", 1) > 1 else "") + "</span>"
            for r in rows)
        st.markdown(f"👥 **On now ({len(rows)})**: {people}", unsafe_allow_html=True)

    with box:
        _panel()
        if st.button("Sign out", key="_gp_out"):
            sign_out(app)
            st.rerun()


def _esc(s: str) -> str:
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace("*", "\\*").replace("_", "\\_").replace("`", "\\`"))
