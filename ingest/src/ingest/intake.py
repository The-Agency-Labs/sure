"""Files downloaded statements into the raw tree the loader reads.

A download arrives in ``<inbox>/<institution>/<account_ref>/<any name>``
(the desktop watcher puts it there, already identified). Intake reads the
dates it covers with the institution's parser and moves it to
``raw/<institution>/<year>/<account_ref>__<first>_<last>.<ext>``, where the
loader picks it up. A file whose contents are already in raw is dropped from
the inbox; one that cannot be parsed goes to ``<inbox>/_review``.

Intake needs no network and no Sure key: it only reads the inbox and writes
raw. ``raw/.intake.json`` records each file's SHA-256 so a download that comes
twice is filed once.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import os
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from .parsers import ParseError

log = logging.getLogger(__name__)

REVIEW_DIR = "_review"
LEDGER = ".intake.json"
SUFFIXES = {".csv", ".pdf", ".xlsx", ".json", ".qfx", ".ofx"}


@dataclass
class IntakeStats:
    filed: list[str] = field(default_factory=list)
    duplicates: int = 0
    review: list[str] = field(default_factory=list)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def covered_dates(parsed) -> list[str]:
    dates = [r.date for r in parsed.records] + [t.date for t in parsed.trades] + [h.date for h in parsed.holdings]
    if parsed.balance:
        dates.append(parsed.balance.date)
    return sorted(d for d in dates if d)


class Intake:
    def __init__(self, config: dict, inbox: Path, raw_root: Path, *, dates):
        """`dates(institution, path)` lists the dates a file covers
        (Loader.covered_dates); `path` is named ``<account_ref>__…`` as raw
        files are."""
        self.config = config
        self.inbox = inbox
        self.raw_root = raw_root
        self.dates_of = dates
        self.ledger_path = raw_root / LEDGER
        self.ledger = json.loads(self.ledger_path.read_text()) if self.ledger_path.exists() else {}

    def pending(self) -> list[tuple[str, str, Path]]:
        out = []
        for path in sorted(self.inbox.glob("*/*/*")):
            institution, account_ref = path.parts[-3], path.parts[-2]
            if institution == REVIEW_DIR or not path.is_file() or path.name.startswith("."):
                continue
            out.append((institution, account_ref, path))
        return out

    def run(self) -> IntakeStats:
        stats = IntakeStats()
        for institution, account_ref, path in self.pending():
            try:
                self._file(institution, account_ref, path, stats)
            except (ParseError, ValueError, OSError) as exc:
                log.warning("review: %s/%s/%s: %s", institution, account_ref, path.name, exc)
                self._to_review(institution, account_ref, path, str(exc))
                stats.review.append(f"{institution}/{account_ref}/{path.name}")
        self._save()
        return stats

    def _file(self, institution: str, account_ref: str, path: Path, stats: IntakeStats) -> None:
        if path.suffix.lower() not in SUFFIXES:
            raise ParseError(f"{path.suffix or 'no extension'}: not a statement file")
        if institution not in self.config.get("formats", {}):
            raise ParseError(f"no format configured for {institution}")
        if f"{institution}:{account_ref}" not in self.config.get("accounts", {}):
            raise ParseError(f"no Sure account mapped for {institution}:{account_ref}")

        digest = sha256(path)
        if digest in self.ledger:
            path.unlink()
            stats.duplicates += 1
            return

        ext = path.suffix.lower()
        dates = self._dates(institution, account_ref, path, ext)
        if not dates:
            raise ParseError("nothing dated in it: not a statement this parser reads")
        first, last = dates[0], dates[-1]
        year_dir = self.raw_root / institution / last[:4]
        year_dir.mkdir(parents=True, exist_ok=True)
        target = year_dir / f"{account_ref}__{first}_{last}{ext}"
        n = 2
        while target.exists():
            target = year_dir / f"{account_ref}__{first}_{last}_{n}{ext}"
            n += 1

        shutil.copyfile(path, target)
        os.chmod(target, 0o640)
        path.unlink()
        rel = str(target.relative_to(self.raw_root))
        self.ledger[digest] = {"raw": rel, "filed_at": dt.datetime.now().isoformat(timespec="seconds")}
        stats.filed.append(rel)

    def _dates(self, institution: str, account_ref: str, path: Path, ext: str) -> list[str]:
        # Parsers read the account from the file name, so parse a copy named
        # the way raw files are.
        with tempfile.TemporaryDirectory() as tmp:
            probe = Path(tmp) / f"{account_ref}__download{ext}"
            shutil.copyfile(path, probe)
            return self.dates_of(institution, probe)

    def _to_review(self, institution: str, account_ref: str, path: Path, reason: str) -> None:
        review = self.inbox / REVIEW_DIR
        review.mkdir(exist_ok=True)
        target = review / f"{institution}__{account_ref}__{path.name}"
        shutil.move(str(path), target)
        target.with_suffix(target.suffix + ".reason.txt").write_text(reason + "\n")

    def _save(self) -> None:
        tmp = self.ledger_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.ledger, indent=2, sort_keys=True))
        os.replace(tmp, self.ledger_path)
