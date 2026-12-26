"""Relabel daily-history rows that a broker-connected server tagged with the
broker's name. History always came from Yahoo; only the label was wrong.

Dry run by default. --apply copies store/history to store/history.bak-<stamp>
first, then rewrites each file in place.
"""

import argparse
import shutil
import sys
from datetime import datetime

from shunkan.store.store import STORE_DIR, _read_parquet, _write_parquet

BROKERS = {"Kite", "Groww", "Zerodha"}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--to", default="yahoo")
    a = ap.parse_args(argv)
    root = STORE_DIR / "history"
    files = sorted(root.glob("*.parquet"))
    hits = []
    for p in files:
        df = _read_parquet(p)
        if df is None or "source" not in df:
            continue
        n = int(df["source"].isin(BROKERS).sum())
        if n:
            hits.append((p, df, n))
    rows = sum(n for _, _, n in hits)
    print(f"{root}: {len(hits)} of {len(files)} files, {rows:,} rows labelled {sorted(BROKERS)} -> {a.to!r}")
    if not a.apply or not hits:
        print("dry run" if hits else "nothing to do")
        return 0
    bak = root.with_name(f"history.bak-{datetime.now():%Y%m%d-%H%M%S}")
    shutil.copytree(root, bak)
    print(f"backup: {bak}")
    for p, df, _ in hits:
        df.loc[df["source"].isin(BROKERS), "source"] = a.to
        _write_parquet(p, df)
    left = sum(int(_read_parquet(p)["source"].isin(BROKERS).sum()) for p, _, _ in hits)
    print(f"rewritten {len(hits)} files; broker labels left: {left}")
    return 1 if left else 0


if __name__ == "__main__":
    sys.exit(main())
