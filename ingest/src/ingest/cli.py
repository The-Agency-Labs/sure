"""ingest open | watch | sort (desktop) · intake | load | coverage (finance VM) · scrape | repair | check"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import os
import shutil
import sys
from decimal import Decimal
from pathlib import Path

from .canonical import Record

DEFAULT_CONFIG = "/etc/ingest/ingest.json"
log = logging.getLogger("ingest")


def load_config(path: str | None) -> dict:
    path = path or os.environ.get("INGEST_CONFIG", DEFAULT_CONFIG)
    return json.loads(Path(path).read_text())


# Config paths may use ${VARS}: the containers set them to their own mount
# points, deploy/ingest/env.sh to the stack's folders on the VM.
PATH_DEFAULTS = {
    "raw": "${FINANCE_DIR}/raw",
    "inbox": "${FINANCE_DIR}/inbox",
    "normalized": "${FINANCE_DIR}/normalized",
    "bundles": "${STATE_DIR}/bundles",
    "review": "${STATE_DIR}/review",
    "queue": "${STATE_DIR}/repair-queue",
    "secrets": "${SECRETS_DIR}",
    "credentials": "${CREDENTIALS_DIR}",
    "banks": "${BANKS_DIR}",
}
CONFIG_KEYS = {"queue": "repair_queue"}


def expand(value: str) -> Path:
    out = os.path.expandvars(value)
    if "$" in out:
        raise SystemExit(f"path {value!r} uses a variable that isn't set (run host tools through deploy/ingest/ingest.sh)")
    return Path(out)


class Paths:
    """Config paths, each expanded only when used (a container has no credentials dir)."""

    def __init__(self, cfg: dict):
        self._raw = cfg.get("paths", {})

    def __getitem__(self, key: str) -> Path:
        return expand(self._raw.get(CONFIG_KEYS.get(key, key), PATH_DEFAULTS[key]))


def paths(cfg: dict) -> Paths:
    return Paths(cfg)


def read_secret_file(path: str | None) -> str | None:
    if not path:
        return None
    path = str(expand(path))
    try:
        return Path(path).read_text().strip() or None
    except FileNotFoundError:
        return None


def notifier(cfg: dict):
    """Push target, from "notify": {"type": "webhook" | "ntfy" | "none", ...}."""
    from .notify import NtfyNotifier, NullNotifier, WebhookNotifier

    n = cfg.get("notify") or {}
    kind = n.get("type", "none")
    if kind == "webhook":
        return WebhookNotifier(n["url"], read_secret_file(n.get("token_file")))
    if kind == "ntfy":
        return NtfyNotifier(n["url"], n["topic"], read_secret_file(n.get("token_file")))
    log.warning("no push target configured: failures are only in the logs")
    return NullNotifier()


def cmd_scrape(args, cfg) -> int:
    from .notify import MfaServer, NoWaitCodes, TerminalCodes
    from .runner import RunConfig, Runner
    from .secrets import DirStore
    from .steps import Script

    p = paths(cfg)
    script = Script.load(p["banks"] / f"{args.bank}.json")
    if script.placeholder:
        log.error("%s.json is still a placeholder: record the real flow first (see README)", args.bank)
        return 2
    browser = cfg.get("browser", {})
    mfa = cfg.get("mfa", {})
    run_cfg = RunConfig(
        raw_root=p["raw"],
        profile_dir=p["secrets"] / "profiles" / args.bank,
        bundle_root=p["bundles"],
        headless=browser.get("headless", False),
        attach=browser.get("attach", True),
        channel=browser.get("channel", "chrome"),
        chromium_sandbox=browser.get("chromium_sandbox", True),
        locale=os.environ.get("INGEST_LOCALE") or browser.get("locale"),
        timezone_id=os.environ.get("INGEST_TIMEZONE") or browser.get("timezone"),
        mfa_timeout_s=mfa.get("timeout_s", 300),
        full_history=args.full_history,
        hold_s=args.hold * 60,
        hold_dir=p["bundles"] / f".hold-{args.bank}",
    )
    log.info("%s: %s history", args.bank, "full" if args.full_history else "recent")
    note = notifier(cfg)
    # By hand: type the code in the terminal. Unattended: "stop" (default) ends the
    # run with a push; "form" waits on a one-time page on the LAN/tailnet.
    if args.interactive:
        codes = TerminalCodes()
    elif args.code_form or mfa.get("unattended", "stop") == "form":
        codes = MfaServer(mfa.get("bind", "0.0.0.0"), mfa.get("port", 8765), mfa["public_base"], note)
    else:
        codes = NoWaitCodes(note, script.institution)
    # scrape.sh decrypts this bank's logins into RAM and mounts them here.
    store = DirStore(Path(os.environ.get("INGEST_CREDENTIALS_DIR", "/run/ingest-creds")))
    try:
        result = Runner(script, run_cfg, store, codes, note).run()
    finally:
        store.close()
    for pattern, reason in result.aborted_requests:
        log.info("aborted request: %s (%s)", pattern, reason)
    if result.ok:
        log.info("%s: %d file(s) downloaded", args.bank, len(result.downloads))
        return 0
    log.error("%s failed: %s", args.bank, result.error)
    return 1


def cmd_load(args, cfg) -> int:
    from .loader import Loader
    from .sure import SureClient

    p = paths(cfg)
    client = None
    if not args.dry_run:
        key = read_secret_file(cfg["sure"]["api_key_file"])
        if not key:
            log.error("no Sure API key at %s", cfg["sure"]["api_key_file"])
            return 2
        client = SureClient(cfg["sure"]["url"], key)
    stats = Loader(cfg, p["raw"], p["normalized"], p["review"], client).run(dry_run=args.dry_run)
    log.info(
        "files %d, new %d, already present %d, trades %d, balances %d, review %d, errors %d",
        stats.files, stats.created, stats.existing, stats.trades, stats.balances, len(stats.review), len(stats.errors),
    )
    if stats.review or stats.errors:
        notifier(cfg).notify("Finance sync: some files need review.")
        return 1
    return 0


def recent_amounts(normalized: Path, days: int = 120) -> list[Decimal]:
    cutoff = (dt.date.today() - dt.timedelta(days=days)).isoformat()
    out = set()
    for f in normalized.glob("*/*.jsonl"):
        for line in f.read_text().splitlines():
            r = Record.from_json(line)
            if r.date >= cutoff:
                out.add(abs(r.amount))
    return sorted(out)


def sensitive_values(cfg: dict, p: Paths) -> list[str]:
    from .secrets import SystemdCredsStore

    values: list[str] = []
    extra = expand(str(cfg.get("repair", {}).get("sensitive_file", p["secrets"] / "sensitive.json")))
    if extra.exists():
        values += json.loads(extra.read_text()).get("values", [])
    else:
        log.warning("no %s: personal details (name, address, phone, email) are not being checked", extra)
    if p["credentials"].is_dir():
        values += SystemdCredsStore(p["credentials"]).all_values()
    else:
        log.warning("no %s: bank logins are not being checked", p["credentials"])
    return values


def cmd_repair(args, cfg) -> int:
    from .repair import ModelEndpoint, RepairIO, repair

    p = paths(cfg)
    r = cfg.get("repair", {})
    endpoint = ModelEndpoint(url=args.endpoint or r.get("url", ""), model=args.model or r.get("model", ModelEndpoint.model))
    if not endpoint.url:
        print("Set repair.url in the config (or pass --endpoint): the Ollama host to ask.")
        return 2
    queue_dir = p["queue"]
    if args.queue:
        bundles = sorted(d for d in queue_dir.iterdir() if d.is_dir()) if queue_dir.exists() else []
    else:
        bundles = [Path(args.bundle)]
    if not bundles:
        print("Repair queue is empty.")
        return 0
    values = sensitive_values(cfg, p)
    amounts = recent_amounts(p["normalized"])
    status = 0
    for bundle in bundles:
        print(f"\n### {bundle.name}")
        outcome = repair(
            bundle,
            endpoint=endpoint,
            sensitive_values=values,
            recent_amounts=amounts,
            io=RepairIO(),
            notifier=notifier(cfg),
            queue_dir=queue_dir,
            script_path=Path(args.script) if args.script else None,
        )
        print(f"-> {outcome}")
        if args.queue and outcome in ("applied", "not_applied", "rejected"):
            shutil.rmtree(bundle)  # handled; "declined", "blocked" and "queued" stay for another try
        status |= outcome not in ("applied",)
    return status


def cmd_due(args, cfg) -> int:
    from .schedule import ScheduleError, due_banks

    today = dt.date.fromisoformat(args.today) if args.today else dt.date.today()
    banks_list = Path(args.list) if args.list else expand("${STACK_DIR}/config/banks.list")
    state = Path(args.state) if args.state else expand("${STATE_DIR}/last-success")
    try:
        banks = due_banks(banks_list.read_text(), state, today)
    except ScheduleError as exc:
        print(f"banks list: {exc}", file=sys.stderr)
        return 2
    print("\n".join(banks))
    return 0


def cmd_clean_recording(args, cfg) -> int:
    from .clean_recording import main_clean

    return main_clean(Path(args.recording), args.keep or [], Path(args.check) if args.check else None)


def cmd_pdf_structure(args, cfg) -> int:
    from .pdf_structure import main_structure

    return main_structure(Path(args.pdf), args.keep or [], Path(args.check) if args.check else None)


def cmd_record(args, cfg) -> int:
    from .record import record

    return record(args.url, Path(args.output), args.channel, args.chrome, args.diagnose)


def cmd_check(args, cfg) -> int:
    from .steps import Script

    script = Script.load(Path(args.script))
    print(f"{script.institution}: {len(script.login)} login step(s), {len(script.steps)} step(s); OK")
    return 0


DESKTOP_CONFIG = "~/.config/ingest/desktop.json"


def cmd_intake(args, cfg) -> int:
    from .intake import Intake
    from .loader import Loader

    p = paths(cfg)
    loader = Loader(cfg, p["raw"], p["normalized"], p["review"], None)
    stats = Intake(cfg, p["inbox"], p["raw"], dates=loader.covered_dates).run()
    log.info("filed %d, duplicates dropped %d, review %d", len(stats.filed), stats.duplicates, len(stats.review))
    return 1 if stats.review else 0


def cmd_coverage(args, cfg) -> int:
    """Prints, for every mapped account, the date of its newest transaction in
    Sure: what `ingest open` shows as the checklist."""
    from .sure import SureClient

    key = read_secret_file(cfg["sure"]["api_key_file"])
    if not key:
        log.error("no Sure API key at %s", cfg["sure"]["api_key_file"])
        return 2
    client = SureClient(cfg["sure"]["url"], key)
    ids = {a["name"].strip(): a["id"] for a in client.accounts()}
    rows = []
    for ref, name in sorted(cfg.get("accounts", {}).items()):
        account_id = ids.get(name.strip())
        rows.append({"account": ref, "name": name.strip(),
                     "last": client.last_transaction_date(account_id) if account_id else None,
                     "in_sure": account_id is not None})
    print(json.dumps(rows))
    return 0


def _desk(args):
    from .desk import Desk, load_desktop_config

    return Desk(load_desktop_config(Path(args.desktop_config)))


def cmd_sort(args, _cfg) -> int:
    result = _desk(args).sort_once()
    for name in result["sent"]:
        print(f"sent    {name}")
    for name in result["unknown"]:
        print(f"unknown {name}  (no identify rule matches; left in place)")
    return 0 if result["process_ok"] in (None, True) else 1


def cmd_watch(args, _cfg) -> int:
    try:
        _desk(args).watch(interval=args.interval)
    except KeyboardInterrupt:
        pass
    return 0


def cmd_open(args, _cfg) -> int:
    desk = _desk(args)
    try:
        rows = desk.coverage()
    except Exception as exc:  # noqa: BLE001 - the sites still open without the checklist
        log.warning("no checklist: %s", exc)
        rows = []
    today = dt.date.today()
    for row in rows:
        last = row.get("last")
        if not row.get("in_sure"):
            note = "not in Sure"
        elif not last:
            note = "no transactions yet"
        else:
            days = (today - dt.date.fromisoformat(last)).days
            note = f"newest transaction {last} ({days} days ago)"
        print(f"{row['name']:<32} {note}")
    import webbrowser

    for site in desk.config.get("sites") or []:
        webbrowser.open_new_tab(site["url"])
        print(f"opened  {site['name']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ingest")
    parser.add_argument("--config", help=f"config file (default $INGEST_CONFIG or {DEFAULT_CONFIG})")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("scrape", help="run one bank script")
    s.add_argument("bank")
    s.add_argument("--interactive", action="store_true", help="started by hand: ask for any verification code in the terminal")
    s.add_argument("--full-history", action="store_true", help="fetch all the history the bank offers (first run, catch-up), not just its latest window")
    s.add_argument("--hold", type=float, default=0, metavar="MINUTES", help="debugging: when a step fails, keep the signed-in browser open and take commands from <bundles>/.hold-<bank>/command.json (deploy/ingest/hold.sh) (try steps, resume, stop); ends after MINUTES without a command")
    s.add_argument("--code-form", action="store_true", help="ask for any verification code on the one-time web page (mfa.public_base), even if mfa.unattended is \"stop\"")
    s.set_defaults(fn=cmd_scrape)

    for name, fn, help_text in (
        ("open", cmd_open, "desktop: open every statements site in your browser, with what each account is missing"),
        ("sort", cmd_sort, "desktop: hand recognised downloads to the finance VM once"),
        ("watch", cmd_watch, "desktop: keep handing recognised downloads to the finance VM"),
    ):
        s = sub.add_parser(name, help=help_text)
        s.add_argument("--desktop-config", default=DESKTOP_CONFIG)
        if name == "watch":
            s.add_argument("--interval", type=float, default=3.0, help="seconds between looks at Downloads")
        s.set_defaults(fn=fn, no_config=True)

    s = sub.add_parser("intake", help="file the downloads in the inbox into raw, named by account and period")
    s.set_defaults(fn=cmd_intake)

    s = sub.add_parser("coverage", help="print each mapped account's newest transaction date in Sure (JSON)")
    s.set_defaults(fn=cmd_coverage)

    s = sub.add_parser("load", help="parse new raw files and load them into Sure")
    s.add_argument("--dry-run", action="store_true", help="parse and write JSONL only")
    s.set_defaults(fn=cmd_load)

    s = sub.add_parser("repair", help="propose a fix for a failure bundle (asks before sending and before applying)")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("bundle", nargs="?")
    g.add_argument("--queue", action="store_true", help="work through queued bundles")
    s.add_argument("--script", help="script path, if not where the bundle says")
    s.add_argument("--endpoint", help="override the Ollama-compatible endpoint URL")
    s.add_argument("--model")
    s.set_defaults(fn=cmd_repair)

    s = sub.add_parser("due", help="print the banks due tonight, from banks.list and the last successful runs")
    s.add_argument("--list", help="default: $STACK_DIR/config/banks.list")
    s.add_argument("--state", help="default: $STATE_DIR/last-success")
    s.add_argument("--today", help="YYYY-MM-DD, for checking a schedule")
    s.set_defaults(fn=cmd_due, no_config=True)

    s = sub.add_parser("clean-recording", help="strip a codegen recording down to a shareable skeleton")
    s.add_argument("recording", help="the file written by: playwright codegen --target python -o <file>")
    s.add_argument("--keep", nargs="*", help="extra words you are happy to share (e.g. the bank's brand)")
    s.add_argument("--check", help='JSON {"values": [...]}: refuse to print if any of them remain')
    s.set_defaults(fn=cmd_clean_recording, no_config=True)

    s = sub.add_parser("pdf-structure", help="show a statement PDF's layout with every value masked")
    s.add_argument("pdf")
    s.add_argument("--keep", nargs="*", help="extra words you are happy to share")
    s.add_argument("--check", help='JSON {"values": [...]}: refuse to print if any of them remain')
    s.set_defaults(fn=cmd_pdf_structure, no_config=True)

    s = sub.add_parser("record", help="record a bank routine in a browser set up like the scraper")
    s.add_argument("url")
    s.add_argument("-o", "--output", required=True, help="where the recording goes (use /dev/shm: it holds what you type)")
    s.add_argument("--channel", help="chrome to use installed Google Chrome; default is Playwright's Chromium")
    s.add_argument("--chrome", help="path to a Google Chrome binary (overrides --channel)")
    s.add_argument("--diagnose", action="store_true", help="print refused/failed requests (path shape and status only)")
    s.set_defaults(fn=cmd_record, no_config=True)

    s = sub.add_parser("check", help="validate a bank script")
    s.add_argument("script")
    s.set_defaults(fn=cmd_check, no_config=True)

    args = parser.parse_args(argv)
    os.umask(0o027)  # nothing we write is world-readable
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    from .scrub import LongNumberFilter

    for handler in logging.getLogger().handlers:
        handler.addFilter(LongNumberFilter())
    cfg = {} if getattr(args, "no_config", False) else load_config(args.config)
    return args.fn(args, cfg)


if __name__ == "__main__":
    sys.exit(main())
