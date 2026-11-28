"""File names built from symbols, safe on Windows as well as Mac and Linux.

Tickers carry characters Windows refuses in a file name (`US:AAPL`, `BRK/B`)
or that shells mangle (`^NSEI`, `EURUSD=X`). Every such name goes through
`safe_name`; `legacy` keeps a store written under the raw spelling readable.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

_UNSAFE = re.compile(r'[<>:"/\\|?*^=\x00-\x1f]')
_RESERVED = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
             *(f"{d}{i}" for d in ("COM", "LPT") for i in "123456789\u00b9\u00b2\u00b3")}


def _stem(name: str) -> str:
    return name.partition(".")[0].rstrip(" ")


def reserved(name: str) -> bool:
    """Whether Windows reads the file name as a device: the part before the
    first dot, trailing spaces dropped, is one (`PRN.NS` and `nul .x` are)."""
    return _stem(str(name)).upper() in _RESERVED


def safe_name(name: str) -> str:
    """The same spelling for the same symbol on every OS; `/ ^ = :` map to `_`
    exactly as the history store always has, so its files keep their names. A
    device stem gets its `_` before the first dot, since `PRN.NS_` is still PRN."""
    out = _UNSAFE.sub("_", str(name)).rstrip(" .") or "_"
    if reserved(out):
        head, dot, tail = out.partition(".")
        out = f"{head}_{dot}{tail}"
    return out


def legacy(base: Path, name: str, suffix: str = "") -> Path:
    """`base/<safe>suffix`, unless only the raw spelling exists there (a store
    written before names were made safe), which is then the one used. Windows
    never wrote a device name, so there the raw spelling is never probed."""
    safe = base / f"{safe_name(name)}{suffix}"
    raw = base / f"{name}{suffix}"
    if (raw == safe or safe.exists() or "/" in name or "\\" in name
            or (os.name == "nt" and reserved(raw.name))):
        return safe
    try:
        if raw.exists():
            return raw
    except (OSError, ValueError):
        pass
    return safe


def history_file(folder: Path, symbol: str) -> Path:
    """The history store's file for a symbol. Its names always mapped `/ ^ = :`
    to `_` and nothing else, so a file written that way (`CON.DE.parquet` on a
    Mac) keeps reading after `safe_name` took over (`CON_.DE.parquet`)."""
    return legacy(Path(folder), re.sub(r"[/^=:]", "_", str(symbol)), ".parquet")
