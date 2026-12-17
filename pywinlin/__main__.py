"""python -m pywinlin --port 5909 [--host 0.0.0.0] [--root DIR ...]"""
from __future__ import annotations

import argparse
import os
import sys

from .app import serve
from .fsops import default_roots


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="pywinlin", description="WinSCP-like web file transfer")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=5909)
    ap.add_argument("--root", action="append", default=None,
                    help="a folder that may be browsed (repeatable; default: $PYWINLIN_ROOTS, "
                         "else your home)")
    ap.add_argument("--ask", action="store_true", help="accepted for the guihub launcher; no Ask AI page here")
    a, extra = ap.parse_known_args(argv)
    if extra:
        print(f"pyWinLin: ignoring {' '.join(extra)}", file=sys.stderr)
    roots = a.root or [r for r in os.environ.get("PYWINLIN_ROOTS", "").split(":") if r] or default_roots()
    if a.host not in ("127.0.0.1", "localhost", "::1") and not os.environ.get("PYWINLIN_PASSWORD_HASH"):
        print("pyWinLin: a network-facing instance needs a password (./run PORT PASSWORD)", file=sys.stderr)
        return 2
    serve(a.host, a.port, roots)
    return 0


if __name__ == "__main__":
    sys.exit(main())
