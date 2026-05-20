# -*- coding: utf-8 -*-
"""내부 앵커 점검: py docs/verify_program_guide.py (저장소 루트 또는 docs에서 실행)."""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HTML = ROOT / "docs" / "sori-program-guide.html"


def main() -> int:
    if not HTML.is_file():
        print(f"Missing {HTML}", file=sys.stderr)
        return 2
    text = HTML.read_text(encoding="utf-8")
    ids = set(re.findall(r'\bid\s*=\s*"([^"]+)"', text)) | set(
        re.findall(r"\bid\s*=\s*'([^']+)'", text)
    )
    hrefs = [
        h
        for h in re.findall(r'href\s*=\s*"#([^"]*)"', text)
        if h and not h.startswith(("http://", "https://"))
    ]
    missing = sorted({h for h in hrefs if h not in ids})
    if missing:
        print(f"FAIL: {len(missing)} anchor(s) missing id in document", file=sys.stderr)
        for m in missing[:40]:
            print(f"  #{m}", file=sys.stderr)
        if len(missing) > 40:
            print(f"  ... +{len(missing) - 40} more", file=sys.stderr)
        return 1
    print(f"OK: ids={len(ids)} internal_hrefs={len(hrefs)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
