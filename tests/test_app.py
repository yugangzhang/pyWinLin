"""pyWinLin server tests: python -m pytest tests/."""
import hashlib
import io
import os
import zipfile

import pytest

from pywinlin.app import create_app
from pywinlin.fsops import Denied, Space

PW = "s3cret"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("GUIHUB_PRESENCE", str(tmp_path / "presence"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    root = tmp_path / "root"
    (root / "sub").mkdir(parents=True)
    (root / "a.txt").write_text("hello")
    (root / "sub" / "b.bin").write_bytes(os.urandom(3000))
    (root / "empty").mkdir()
    (root / ".ssh").mkdir()
    (root / ".ssh" / "id_rsa").write_text("KEY")
    app = create_app(5961, [str(root)], hashlib.sha256(PW.encode()).hexdigest())
    app.testing = True
    c = app.test_client()
    return c, root, tmp_path


def login(c, pw=PW):
    return c.post("/login", data={"name": "Tester", "password": pw})


def test_needs_sign_in(env):
    c, root, _ = env
    assert c.get("/api/list").status_code == 401
    assert c.get("/").status_code == 302
    r = login(c, "wrong")
    assert r.status_code == 401
    assert c.get("/api/list").status_code == 401
    assert login(c).status_code == 302
    assert c.get("/api/list").status_code == 200


def test_lockout_after_wrong_passwords(env, monkeypatch):
    c, root, _ = env
    monkeypatch.setattr("pywinlin.app.time.sleep", lambda s: None)
    for _ in range(5):
        assert login(c, "nope").status_code == 401
    assert login(c).status_code == 429


def test_presence_file(env):
    c, root, tmp = env
    login(c)
    c.get("/api/info")
    assert "Tester" in (tmp / "presence" / "5961.json").read_text()


def test_listing_hides_private_and_rejects_escape(env):
    c, root, _ = env
    login(c)
    j = c.get("/api/list", query_string={"path": str(root)}).get_json()
    names = {e["name"] for e in j["entries"]}
    assert names == {"a.txt", "sub", "empty"}
    assert c.get("/api/list", query_string={"path": str(root / ".ssh")}).status_code == 403
    assert c.get("/api/list", query_string={"path": str(root / ".." )}).status_code == 403
    assert c.get("/api/download", query_string={"path": str(root / "sub/../../etc/passwd")}).status_code == 403
    assert c.get("/api/download", query_string={"path": "/etc/passwd"}).status_code == 403


def test_chunked_upload_resume_and_finish(env):
    c, root, _ = env
    login(c)
    data = os.urandom(100_000)
    j = c.post("/api/upload/init", json={"folder": str(root), "rel": "new/deep/x.bin", "size": len(data),
                                         "mtime": 1_600_000_000, "policy": "skip_same"}).get_json()
    assert j["action"] == "upload" and j["offset"] == 0
    path = j["path"]
    assert path == str(root / "new/deep/x.bin")
    r = c.put("/api/upload/chunk", query_string={"path": path, "size": len(data), "offset": 0}, data=data[:40_000])
    assert r.get_json()["have"] == 40_000
    # A chunk at the wrong offset tells the browser where the server is.
    r = c.put("/api/upload/chunk", query_string={"path": path, "size": len(data), "offset": 10}, data=b"zz")
    assert r.status_code == 409 and r.get_json()["have"] == 40_000
    # Starting again (new tab, after a disconnect) resumes.
    j = c.post("/api/upload/init", json={"folder": str(root), "rel": "new/deep/x.bin", "size": len(data),
                                         "policy": "skip_same"}).get_json()
    assert j["offset"] == 40_000
    assert c.get("/api/upload/status", query_string={"path": path, "size": len(data)}).get_json()["have"] == 40_000
    # Finishing early is refused.
    assert c.post("/api/upload/finish", json={"path": path, "size": len(data)}).status_code == 409
    c.put("/api/upload/chunk", query_string={"path": path, "size": len(data), "offset": 40_000}, data=data[40_000:])
    r = c.post("/api/upload/finish", json={"path": path, "size": len(data), "mtime": 1_600_000_000})
    assert r.status_code == 200
    assert (root / "new/deep/x.bin").read_bytes() == data
    assert int(os.stat(root / "new/deep/x.bin").st_mtime) == 1_600_000_000
    assert not [p for p in os.listdir(root / "new/deep") if p.endswith("winlin-part")]
    # Same size and date: skipped. Rename policy: a second copy.
    j = c.post("/api/upload/init", json={"folder": str(root), "rel": "new/deep/x.bin", "size": len(data),
                                         "mtime": 1_600_000_000, "policy": "skip_same"}).get_json()
    assert j["action"] == "skip"
    j = c.post("/api/upload/init", json={"folder": str(root), "rel": "new/deep/x.bin", "size": len(data),
                                         "policy": "rename"}).get_json()
    assert j["path"].endswith("x (1).bin")


def test_empty_file_and_bad_rel(env):
    c, root, _ = env
    login(c)
    j = c.post("/api/upload/init", json={"folder": str(root), "rel": "zero.dat", "size": 0}).get_json()
    assert c.post("/api/upload/finish", json={"path": j["path"], "size": 0}).status_code == 200
    assert (root / "zero.dat").read_bytes() == b""
    for rel in ("../evil.txt", "a/../../evil.txt", ".ssh/authorized_keys"):
        r = c.post("/api/upload/init", json={"folder": str(root), "rel": rel, "size": 1})
        assert r.status_code == 403, rel


def test_download_range(env):
    c, root, _ = env
    login(c)
    r = c.get("/api/download", query_string={"path": str(root / "a.txt")})
    assert r.data == b"hello" and "attachment" in r.headers["Content-Disposition"]
    r = c.get("/api/download", query_string={"path": str(root / "a.txt")}, headers={"Range": "bytes=1-3"})
    assert r.status_code == 206 and r.data == b"ell"


def test_zip_stream(env):
    c, root, _ = env
    login(c)
    r = c.post("/api/zip", data={"path": [str(root / "sub"), str(root / "a.txt"), str(root / "empty")], "name": "pack"})
    assert r.status_code == 200 and "pack.zip" in r.headers["Content-Disposition"]
    z = zipfile.ZipFile(io.BytesIO(r.data))
    assert z.testzip() is None
    names = set(z.namelist())
    assert {"sub/b.bin", "a.txt", "empty/"} <= names
    assert z.read("sub/b.bin") == (root / "sub" / "b.bin").read_bytes()


def test_mkdir_rename_move_delete(env):
    c, root, _ = env
    login(c)
    assert c.post("/api/mkdir", json={"parent": str(root), "name": "d1"}).status_code == 200
    assert c.post("/api/mkdir", json={"parent": str(root), "name": "../x"}).status_code == 403
    assert c.post("/api/rename", json={"path": str(root / "a.txt"), "name": "b.txt"}).status_code == 200
    assert c.post("/api/rename", json={"path": str(root / "b.txt"), "name": "sub"}).status_code == 409
    assert c.post("/api/move", json={"paths": [str(root / "b.txt")], "dest": str(root / "d1")}).status_code == 200
    assert (root / "d1" / "b.txt").exists()
    assert c.post("/api/move", json={"paths": [str(root / "d1")], "dest": str(root / "d1")}).status_code == 403
    assert c.post("/api/delete", json={"paths": [str(root / "d1")]}).status_code == 200
    assert not (root / "d1").exists()
    assert c.post("/api/delete", json={"paths": [str(root)]}).status_code == 403


def test_cross_site_post_refused(env):
    c, root, _ = env
    login(c)
    r = c.post("/api/mkdir", json={"parent": str(root), "name": "z"}, headers={"Origin": "http://evil.example"})
    assert r.status_code == 403


def test_space_deny_and_roots(tmp_path):
    s = Space([str(tmp_path)])
    with pytest.raises(Denied):
        s.check(str(tmp_path) + "x/y")      # a sibling with the same prefix is outside
    with pytest.raises(Denied):
        s.check(str(tmp_path / ".config" / "guihub" / "passwords.json"))
    assert s.check(str(tmp_path / "a" / ".." / "b")) == str(tmp_path / "b")
