#!/usr/bin/env python3
"""UI-adaptation HTTP server — loads SC-centric A→B→C pipeline."""
from pathlib import Path
import runpy

_dir = Path(__file__).resolve().parent
# Execute parts in shared globals so they form one module
_g = globals()
_g["__file__"] = str(Path(__file__).resolve())
_g["__name__"] = "__main__" if __name__ == "__main__" else __name__
for name in ("server_part_a.py", "server_part_b.py", "server_part_c.py"):
    path = _dir / name
    code = path.read_text(encoding="utf-8")
    exec(compile(code, str(path), "exec"), _g)
