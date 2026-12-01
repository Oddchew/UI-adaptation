#!/usr/bin/env python3
"""HTTP server entry: loads full body from sibling gzip+base64 payload parts."""
from __future__ import annotations

import base64
import gzip
from pathlib import Path

_HERE = Path(__file__).resolve()
_dir = _HERE.parent
_parts = []
for i in range(1, 5):
    p = _dir / f"server_body.part{i}.txt"
    if not p.is_file():
        raise FileNotFoundError(f"missing server payload part: {p}")
    _parts.append(p.read_text(encoding="utf-8"))
_payload = "".join(_parts)
_SRC = gzip.decompress(base64.b64decode("".join(_payload.split()))).decode("utf-8")
_g = globals()
_g["__file__"] = str(_HERE)
_g["__name__"] = "__main__" if __name__ == "__main__" else __name__
exec(compile(_SRC, str(_HERE), "exec"), _g)
