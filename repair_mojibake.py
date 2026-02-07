from __future__ import annotations

import json
from pathlib import Path
from typing import Any


BASE = Path(__file__).resolve().parent
TARGET_DIR = BASE / "static" / "content" / "strategies"

FILES = [
    TARGET_DIR / "btc_ltf.meta.json",
    TARGET_DIR / "eth_ltf.meta.json",
]


def fix_text(s: str) -> str:
    """
    Naprawia typowe mojibake: UTF-8 bytes potraktowane jako latin-1/cp1252.
    Jeśli nie da się naprawić, zwraca oryginał.
    """
    if not isinstance(s, str) or not s:
        return s
    try:
        return s.encode("latin1", errors="strict").decode("utf-8", errors="strict")
    except Exception:
        return s


def walk(x: Any) -> Any:
    if isinstance(x, dict):
        return {k: walk(v) for k, v in x.items()}
    if isinstance(x, list):
        return [walk(v) for v in x]
    if isinstance(x, str):
        return fix_text(x)
    return x


def main() -> None:
    changed_any = False

    for p in FILES:
        if not p.exists():
            print(f"SKIP (missing): {p}")
            continue

        raw = p.read_text(encoding="utf-8", errors="replace")
        data = json.loads(raw)

        fixed = walk(data)

        if fixed != data:
            p.write_text(json.dumps(fixed, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"FIXED: {p}")
            changed_any = True
        else:
            print(f"OK (no change): {p}")

    if not changed_any:
        print("Nothing to fix.")


if __name__ == "__main__":
    main()
