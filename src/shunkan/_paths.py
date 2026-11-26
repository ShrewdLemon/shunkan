"""File names built from symbols, safe on Windows as well as Mac and Linux.

Tickers carry characters Windows refuses in a file name (`US:AAPL`, `BRK/B`)
or that shells mangle (`^NSEI`, `EURUSD=X`). Every such name goes through
`safe_name`; `legacy` keeps a store written under the raw spelling readable.
"""

from __future__ import annotations

import re
from pathlib import Path

_UNSAFE = re.compile(r'[<>:"/\\|?*^=\x00-\x1f]')
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
             *(f"LPT{i}" for i in range(1, 10))}


def safe_name(name: str) -> str:
    """The same spelling for the same symbol on every OS; `/ ^ = :` map to `_`
    exactly as the history store always has, so its files keep their names."""
    out = _UNSAFE.sub("_", str(name)).rstrip(" .") or "_"
    return out + "_" if out.split(".")[0].upper() in _RESERVED else out


def legacy(base: Path, name: str, suffix: str = "") -> Path:
    """`base/<safe>suffix`, unless only the raw spelling exists there (a store
    written before names were made safe), which is then the one used."""
    safe = base / f"{safe_name(name)}{suffix}"
    raw = base / f"{name}{suffix}"
    if raw != safe and not safe.exists() and "/" not in name and "\\" not in name:
        try:
            if raw.exists():
                return raw
        except (OSError, ValueError):
            pass
    return safe
