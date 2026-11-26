"""Every configuration run by hand on a symbol is a trial.

The deflated Sharpe is only honest when it counts every look at the data, not
just the one the user chose to validate. The ledger keeps one entry per
distinct configuration per instrument, across sessions; re-running the same
configuration does not add a trial. Every spelling of one instrument is one
bucket (^NSEI, NIFTY50 and NIFTY; RELIANCE and RELIANCE.NS): new entries go
under the instrument id (NSE:NIFTY) and entries an older version kept under
any spelling are still counted, an old bare key for each instrument it could
have meant. A file that cannot be read is moved aside and counting restarts,
and every later count says so until acknowledged.
"""

from __future__ import annotations

import hashlib
import json
import math
import threading
from contextlib import contextmanager
from datetime import date
from pathlib import Path

from shunkan._lock import exclusive
from shunkan.backtest.validate import SearchTrials
from shunkan.markets import instrument_ids, label, resolve


def _norm(v):
    if isinstance(v, dict):
        return {str(k): _norm(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_norm(x) for x in v]
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v


def fingerprint(config: dict) -> str:
    """20 and 20.0 are the same configuration."""
    raw = json.dumps(_norm(config), sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


def _sharpe(v) -> float | None:
    ok = isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
    return float(v) if ok else None


class TrialLedgerError(RuntimeError):
    pass


def _id(symbol: str) -> str:
    try:
        return resolve(symbol).id
    except ValueError:
        return str(symbol).strip().upper()


def _label(iid: str) -> str:
    try:
        return label(iid)
    except ValueError:
        return iid


class TrialLedger:
    """symbol -> {fingerprint: sharpe or None}. `path=None` keeps it in memory."""

    def __init__(self, path: Path | None = None):
        self._path = path
        self._lock = threading.Lock()
        self._runs: dict[str, dict[str, float | None]] = {}

    def _sync(self) -> None:
        """Merge in what other processes wrote, so a stale copy never overwrites them."""
        for sym, disk in self._load().items():
            runs = self._runs.setdefault(sym, {})
            for fp, v in disk.items():
                if runs.get(fp) is None:
                    runs[fp] = v

    def _load(self) -> dict:
        if self._path is None or not self._path.exists():
            return {}
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return self._restart(exc)
        if not isinstance(data, dict) or not all(isinstance(r, dict) for r in data.values()):
            return self._restart("not a symbol -> runs map")
        return {str(sym): {str(fp): _sharpe(v) for fp, v in runs.items()}
                for sym, runs in data.items()}

    def _restart(self, why) -> dict:
        p, day = self._path, date.today().isoformat()
        aside, n = p.with_name(f"{p.name}.corrupt-{day}"), 2
        while aside.exists():
            aside, n = p.with_name(f"{p.name}.corrupt-{day}-{n}"), n + 1
        note, before = self._note_path, self._note()
        try:
            note.write_text(f"ledger restarted {day}: {p} could not be read ({why}) "
                            f"and was moved to {aside}", encoding="utf-8")
            try:
                p.rename(aside)
            except OSError:
                if before is None:
                    note.unlink(missing_ok=True)
                else:
                    note.write_text(before, encoding="utf-8")
                raise
        except OSError as exc:
            raise TrialLedgerError(
                f"trial ledger {p} cannot be read ({why}) or moved aside ({exc}); trial counts "
                f"are never reset silently. To start counting from zero on purpose, move it "
                f"aside: mv {p} {p}.corrupt") from exc
        return {}

    @property
    def _note_path(self) -> Path:
        return self._path.with_suffix(".restarted")

    def _note(self) -> str | None:
        if self._path is None:
            return None
        try:
            return self._note_path.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            return None

    def acknowledge(self) -> str | None:
        """Clear the restart note; returns it, or None when there was none."""
        with self._locked():
            note = self._note()
            if note is not None:
                self._note_path.unlink()
            return note

    @contextmanager
    def _locked(self):
        with self._lock:
            if self._path is None:
                yield
                return
            self._path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with exclusive(self._path.with_suffix(".lock")):
                self._sync()
                yield

    def _save(self) -> None:
        if self._path is None:
            return
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._runs, sort_keys=True))
        tmp.replace(self._path)

    def _bucket(self, sym: str) -> dict[str, float | None]:
        out: dict[str, float | None] = {}
        for key, runs in self._runs.items():
            if key == sym or sym in instrument_ids(key):
                for fp, v in runs.items():
                    if out.get(fp) is None:
                        out[fp] = v
        return out

    def record(self, symbol: str, config: dict, sharpe: float | None = None) -> int:
        return self.record_many(symbol, [(config, sharpe)])

    def record_many(self, symbol: str, items) -> int:
        """Many configurations under one lock and one write: a parameter map
        is a hundred trials, not a hundred rewrites of the file."""
        sym = _id(symbol)
        with self._locked():
            seen, changed = self._bucket(sym), False
            for config, sharpe in items:
                fp, val = fingerprint(config), _sharpe(sharpe)
                if fp not in seen or (seen[fp] is None and val is not None):
                    self._runs.setdefault(sym, {})[fp] = val
                    seen[fp], changed = val, True
            if changed:
                self._save()
            return len(seen)

    def count(self, symbol: str) -> int:
        with self._locked():
            return len(self._bucket(_id(symbol)))

    def trials(self, symbol: str) -> SearchTrials:
        sym = _id(symbol)
        with self._locked():
            runs = self._bucket(sym)
            note = self._note()
        n = max(len(runs), 1)
        sharpes = [s for s in runs.values() if s is not None]
        std = None
        if len(sharpes) > 1:
            mu = sum(sharpes) / len(sharpes)
            sd = math.sqrt(sum((s - mu) ** 2 for s in sharpes) / (len(sharpes) - 1))
            std = max(1.0, sd)
        noun = "configuration" if n == 1 else "configurations"
        source = f"{n} {noun} run on {_label(sym)} in this app"
        if note:
            source += f"; {note}; `shunkan ack-ledger` clears this note"
        return SearchTrials(n_trials=n, sharpe_std=std, source=source)
