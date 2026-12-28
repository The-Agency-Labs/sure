"""The desktop half of manual statement downloads.

You sign in to each site in your own browser and download statements by hand
(``ingest open`` opens them all, with what each account is missing). The
watcher (``ingest watch``) notices each new file in Downloads, works out
which account it belongs to from the rules in your desktop config, keeps a
sorted copy, and hands it to the finance VM, which files and loads it
(``ingest intake`` then ``ingest load`` there).

Desktop config (``~/.config/ingest/desktop.json``; never committed, it names
your accounts):

  {
    "downloads": "~/Downloads",
    "archive": "~/Documents/Statements",
    "remote": {
      "host": "sure",
      "inbox": "/mnt/finance-data/inbox",
      "owner": "2001:2000",
      "process": "<command run on the host after copying: intake, then load>",
      "coverage": "<command run on the host that prints `ingest coverage` JSON>"
    },
    "identify": [
      {"institution": "simplii", "account_ref": "chequing-1234",
       "ext": ["csv"], "filename": "^SIMPLII", "contains": ["1234"]}
    ],
    "sites": [{"name": "Simplii", "url": "https://..."}]
  }

A rule matches when the file's extension is one of `ext`, its name matches the
`filename` regex (if given), and its text contains every string in
`contains` (if given; case-insensitive; PDFs and spreadsheets are read as
text). The first matching rule wins. A file no rule matches is left where it
is.
"""

from __future__ import annotations

import json
import logging
import re
import shlex
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

PARTIAL = (".part", ".crdownload", ".download", ".tmp")
STATEMENT_EXTS = {"csv", "pdf", "xlsx", "qfx", "ofx"}
SETTLE_SECONDS = 2.0


@dataclass(frozen=True)
class Match:
    institution: str
    account_ref: str


def load_desktop_config(path: Path) -> dict:
    return json.loads(path.expanduser().read_text())


def file_text(path: Path) -> str:
    """What `contains` rules read: a CSV's text, a PDF's or spreadsheet's text."""
    ext = path.suffix.lower()
    if ext == ".pdf":
        from pypdf import PdfReader

        return "\n".join(page.extract_text() or "" for page in PdfReader(str(path)).pages)
    if ext == ".xlsx":
        from .parsers.etrade_benefits import read_xlsx

        return "\n".join(" ".join(row) for row in read_xlsx(path))
    return path.read_text(encoding="utf-8-sig", errors="replace")


def identify(path: Path, rules: list[dict], text_of=file_text) -> Match | None:
    ext = path.suffix.lower().lstrip(".")
    text = None
    for rule in rules:
        exts = [e.lower().lstrip(".") for e in rule.get("ext", sorted(STATEMENT_EXTS))]
        if ext not in exts:
            continue
        if rule.get("filename") and not re.search(rule["filename"], path.name, re.IGNORECASE):
            continue
        wanted = [w.lower() for w in rule.get("contains", [])]
        if wanted:
            if text is None:
                try:
                    text = text_of(path).lower()
                except Exception as exc:  # noqa: BLE001 - an unreadable file matches no content rule
                    log.warning("%s: could not read it (%s)", path.name, type(exc).__name__)
                    text = ""
            if not all(w in text for w in wanted):
                continue
        return Match(rule["institution"], rule["account_ref"])
    return None


def settled(path: Path, now: float | None = None) -> bool:
    """A finished download: not a browser's partial file, and not written to
    in the last couple of seconds."""
    if path.name.startswith(".") or path.name.lower().endswith(PARTIAL) or not path.is_file():
        return False
    return (now or time.time()) - path.stat().st_mtime >= SETTLE_SECONDS


def unique_path(path: Path) -> Path:
    n = 2
    out = path
    while out.exists():
        out = path.with_name(f"{path.stem} ({n}){path.suffix}")
        n += 1
    return out


class Desk:
    def __init__(self, config: dict, run=subprocess.run, notify=None):
        self.config = config
        self.downloads = Path(config.get("downloads", "~/Downloads")).expanduser()
        self.archive = Path(config.get("archive", "~/Documents/Statements")).expanduser()
        self.remote = config.get("remote") or {}
        self.rules = config.get("identify") or []
        self.run = run
        self.notify = notify or desktop_notify
        self.warned: set[str] = set()

    def candidates(self) -> list[Path]:
        if not self.downloads.is_dir():
            return []
        return sorted(p for p in self.downloads.iterdir()
                      if p.suffix.lower().lstrip(".") in STATEMENT_EXTS and settled(p))

    def sort_once(self) -> dict:
        """Hands every recognised download to the VM, then has it file and
        load them. Returns counts and names (file names only, never contents)."""
        sent, unknown = [], []
        for path in self.candidates():
            match = identify(path, self.rules)
            if match is None:
                if path.name not in self.warned:
                    self.warned.add(path.name)
                    unknown.append(path.name)
                continue
            self.send(path, match)
            kept = unique_path(self.archive / match.institution / match.account_ref / path.name)
            kept.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(path), kept)
            sent.append(f"{match.institution}/{match.account_ref}/{path.name}")

        processed = None
        if sent:
            processed = self.process()
        if unknown:
            self.notify("Statements: not recognised", ", ".join(unknown))
        if sent:
            ok = processed is not None and processed.returncode == 0
            self.notify("Statements: loaded" if ok else "Statements: some need review",
                        f"{len(sent)} file{'s' if len(sent) != 1 else ''} sent")
        return {"sent": sent, "unknown": unknown, "process_ok": None if processed is None else processed.returncode == 0}

    def send(self, path: Path, match: Match) -> None:
        host, inbox = self.remote["host"], self.remote["inbox"].rstrip("/")
        folder = f"{inbox}/{match.institution}/{match.account_ref}"
        owner = self.remote.get("owner")
        prepare = f"mkdir -p {shlex.quote(folder)}"
        self.run(["ssh", host, prepare], check=True)
        self.run(["scp", "-q", str(path), f"{host}:{folder}/"], check=True)
        if owner:
            self.run(["ssh", host, f"chown -R {shlex.quote(owner)} {shlex.quote(inbox)}"], check=True)

    def process(self):
        command = self.remote.get("process")
        if not command:
            return None
        return self.run(["ssh", self.remote["host"], command], check=False)

    def watch(self, interval: float = 3.0, stop=lambda: False) -> None:
        log.info("watching %s", self.downloads)
        while not stop():
            try:
                self.sort_once()
            except subprocess.CalledProcessError as exc:
                log.error("could not reach %s (%s); will retry", self.remote.get("host"), exc.returncode)
                self.notify("Statements: VM unreachable", "Downloads stay put until it is back")
            time.sleep(interval)

    def coverage(self) -> list[dict]:
        command = self.remote.get("coverage")
        if not command:
            return []
        out = self.run(["ssh", self.remote["host"], command], check=True, capture_output=True, text=True)
        return json.loads(out.stdout or "[]")


def desktop_notify(title: str, body: str) -> None:
    if shutil.which("notify-send"):
        subprocess.run(["notify-send", "--app-name=ingest", title, body], check=False)
    log.info("%s: %s", title, body)
