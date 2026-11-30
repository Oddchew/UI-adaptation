#!/usr/bin/env python3
"""Thin loader: full server body is gzip+base64 (restored after push truncation)."""
import base64, gzip, sys
from pathlib import Path
_HERE = Path(__file__).resolve()
_SRC = gzip.decompress(base64.b64decode(
"""
""".replace("\n", "").replace("\r", "")
)).decode("utf-8")
_g = globals()
_g["__file__"] = str(_HERE)
_g["__name__"] = "__main__" if __name__ == "__main__" else __name__
exec(compile(_SRC, str(_HERE), "exec"), _g)
