#!/usr/bin/env python3
"""HTTP server entry: loads full body from sibling gzip+base64 payload."""
from __future__ import annotations

import base64
import gzip
from pathlib import Path

_HERE = Path(__file__).resolve()
_payload = (_HERE.parent / "server_body.b64.gz.txt").read_text(encoding="utf-8")
_SRC = gzip.decompress(base64.b64decode("".join(_payload.split()))).decode("utf-8")
_g = globals()
_g["__file__"] = str(_HERE)
_g["__name__"] = "__main__" if __name__ == "__main__" else __name__
exec(compile(_SRC, str(_HERE), "exec"), _g)
