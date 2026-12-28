"""Manual downloads: the desktop watcher, intake on the VM, and the loader's
statement filing and Sure-importer CSVs. Made-up data only."""

import json
import os
import subprocess
import time
from decimal import Decimal

from ingest import sure_csv
from ingest.desk import Desk, identify, settled
from ingest.intake import LEDGER, REVIEW_DIR, Intake
from ingest.loader import Loader
from ingest.parsers import Parsed
from ingest.sure import PostResult

CHEQUING = "2026-11-02,COFFEE,4.25,\n2026-11-03,PAYROLL DEPOSIT,,2500.00\n"
CONFIG = {
    "accounts": {"simplii:chequing": "Test Chequing", "broker:cash": "Test Broker"},
    "formats": {
        "simplii": {"parser": "simplii"},
        "broker": {"parser": "sure_csv", "type": "TransactionImport",
                   "columns": {"date_col_label": "Date", "amount_col_label": "Amount", "name_col_label": "Description"},
                   "only": {"Status": "Completed"}},
    },
    "statements": {"upload": True},
}
BROKER = "Date,Description,Amount,Status\n2026-11-01,Deposit,100.00,Completed\n2026-11-02,Pending thing,5.00,Pending\n"


class StubSure:
    def __init__(self):
        self.posted, self.statements, self.imports = [], [], []

    def accounts(self):
        return [{"id": "acct-chequing", "name": "Test Chequing"}, {"id": "acct-broker", "name": "Test Broker "}]

    def post_transaction(self, record, account_id):
        self.posted.append((account_id, record.external_id))
        return PostResult(created=True, id=str(len(self.posted)))

    def upload_statement(self, path, account_id):
        self.statements.append((account_id, path.name))
        return True, "s1"

    def create_import(self, *, kind, account_id, csv, columns, publish=True):
        self.imports.append({"kind": kind, "account_id": account_id, "csv": csv, "columns": columns, "publish": publish})
        return "i1"


def old(path):
    t = time.time() - 60
    os.utime(path, (t, t))
    return path


# -- identify / settled ---------------------------------------------------------

RULES = [
    {"institution": "simplii", "account_ref": "card", "ext": ["csv"], "contains": ["card 9999"]},
    {"institution": "simplii", "account_ref": "chequing", "ext": ["csv"], "filename": "^simplii"},
]


def test_identify_uses_extension_name_and_contents(tmp_path):
    card = tmp_path / "SIMPLII_export.csv"
    card.write_text("header\nCard 9999 summary\n")
    chequing = tmp_path / "simplii_other.csv"
    chequing.write_text("nothing to see\n")
    stranger = tmp_path / "recipe.csv"
    stranger.write_text("flour\n")
    pdf = tmp_path / "simplii.pdf"
    pdf.write_bytes(b"%PDF")

    assert identify(card, RULES).account_ref == "card"
    assert identify(chequing, RULES).account_ref == "chequing"
    assert identify(stranger, RULES) is None
    assert identify(pdf, RULES) is None  # no rule takes PDFs


def test_unreadable_file_matches_no_content_rule(tmp_path):
    f = tmp_path / "x.csv"
    f.write_text("")

    def broken(_):
        raise OSError("nope")

    assert identify(f, RULES[:1], text_of=broken) is None


def test_partial_and_fresh_downloads_are_not_settled(tmp_path):
    part = tmp_path / "a.csv.part"
    part.write_text("x")
    old(part)
    fresh = tmp_path / "b.csv"
    fresh.write_text("x")
    done = tmp_path / "c.csv"
    done.write_text("x")
    old(done)

    assert not settled(tmp_path / "a.csv.part")
    assert not settled(fresh)
    assert settled(done)


# -- desktop watcher -------------------------------------------------------------

def desk_for(tmp_path, calls, process_rc=0):
    def run(cmd, check=False, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, process_rc if cmd[-1] == "PROCESS" else 0, stdout="[]")

    config = {
        "downloads": str(tmp_path / "Downloads"),
        "archive": str(tmp_path / "Statements"),
        "remote": {"host": "vm", "inbox": "/srv/inbox", "owner": "2001:2000", "process": "PROCESS"},
        "identify": RULES,
    }
    (tmp_path / "Downloads").mkdir()
    notes = []
    return Desk(config, run=run, notify=lambda t, b: notes.append((t, b))), notes


def test_sort_sends_recognised_downloads_keeps_a_sorted_copy_and_processes(tmp_path):
    calls = []
    desk, notes = desk_for(tmp_path, calls)
    f = tmp_path / "Downloads" / "simplii_nov.csv"
    f.write_text(CHEQUING)
    old(f)
    other = tmp_path / "Downloads" / "holiday.pdf"
    other.write_bytes(b"%PDF")
    old(other)

    result = desk.sort_once()

    assert result == {"sent": ["simplii/chequing/simplii_nov.csv"], "unknown": ["holiday.pdf"], "process_ok": True}
    assert ["scp", "-q", str(f), "vm:/srv/inbox/simplii/chequing/"] in calls
    assert calls[-1] == ["ssh", "vm", "PROCESS"]
    assert (tmp_path / "Statements" / "simplii" / "chequing" / "simplii_nov.csv").read_text() == CHEQUING
    assert not f.exists() and other.exists()
    assert ("Statements: loaded", "1 file sent") in notes

    # The unknown file is reported once, not on every pass.
    calls.clear()
    assert desk.sort_once() == {"sent": [], "unknown": [], "process_ok": None}
    assert calls == []


def test_sort_reports_a_failed_processing_run(tmp_path):
    calls = []
    desk, notes = desk_for(tmp_path, calls, process_rc=1)
    f = tmp_path / "Downloads" / "simplii_nov.csv"
    f.write_text(CHEQUING)
    old(f)

    assert desk.sort_once()["process_ok"] is False
    assert notes[-1][0] == "Statements: some need review"


def test_a_failed_copy_leaves_the_download_in_place(tmp_path):
    def run(cmd, check=False, **kwargs):
        if cmd[0] == "scp":
            raise subprocess.CalledProcessError(1, cmd)
        return subprocess.CompletedProcess(cmd, 0)

    desk, _ = desk_for(tmp_path, [])
    desk.run = run
    f = tmp_path / "Downloads" / "simplii_nov.csv"
    f.write_text(CHEQUING)
    old(f)

    try:
        desk.sort_once()
    except subprocess.CalledProcessError:
        pass
    assert f.exists()
    assert not (tmp_path / "Statements").exists()


# -- intake -----------------------------------------------------------------------

def intake_for(tmp_path):
    loader = Loader(CONFIG, tmp_path / "raw", tmp_path / "normalized", tmp_path / "review", None)
    (tmp_path / "raw").mkdir(exist_ok=True)
    return Intake(CONFIG, tmp_path / "inbox", tmp_path / "raw", dates=loader.covered_dates)


def drop(tmp_path, institution, ref, name, text):
    p = tmp_path / "inbox" / institution / ref / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


def test_intake_names_files_by_account_and_period_and_drops_repeats(tmp_path):
    drop(tmp_path, "simplii", "chequing", "download.csv", CHEQUING)
    stats = intake_for(tmp_path).run()

    assert stats.filed == ["simplii/2026/chequing__2026-11-02_2026-11-03.csv"]
    assert (tmp_path / "raw" / stats.filed[0]).read_text() == CHEQUING
    assert not any((tmp_path / "inbox").rglob("*.csv"))

    drop(tmp_path, "simplii", "chequing", "download (1).csv", CHEQUING)
    again = intake_for(tmp_path).run()
    assert (again.filed, again.duplicates) == ([], 1)
    assert len(json.loads((tmp_path / "raw" / LEDGER).read_text())) == 1


def test_intake_keeps_two_different_files_for_one_period(tmp_path):
    drop(tmp_path, "simplii", "chequing", "a.csv", CHEQUING)
    drop(tmp_path, "simplii", "chequing", "b.csv", CHEQUING.replace("4.25", "4.50"))
    stats = intake_for(tmp_path).run()

    assert sorted(stats.filed) == ["simplii/2026/chequing__2026-11-02_2026-11-03.csv",
                                   "simplii/2026/chequing__2026-11-02_2026-11-03_2.csv"]


def test_intake_names_sure_importer_csvs_by_their_date_column(tmp_path):
    drop(tmp_path, "broker", "cash", "activity.csv", BROKER)
    assert intake_for(tmp_path).run().filed == ["broker/2026/cash__2026-11-01_2026-11-01.csv"]


def test_intake_sends_unparseable_and_unmapped_files_to_review(tmp_path):
    drop(tmp_path, "simplii", "chequing", "broken.csv", "not,a,statement\n")
    drop(tmp_path, "simplii", "savings", "x.csv", CHEQUING)
    drop(tmp_path, "nobank", "x", "y.csv", CHEQUING)
    stats = intake_for(tmp_path).run()

    assert len(stats.review) == 3 and stats.filed == []
    reasons = sorted(p.read_text() for p in (tmp_path / "inbox" / REVIEW_DIR).glob("*.reason.txt"))
    assert any("no Sure account mapped for simplii:savings" in r for r in reasons)
    assert any("no format configured for nobank" in r for r in reasons)


# -- loader: statements and Sure's importer ------------------------------------------

def raw_file(tmp_path, rel, text):
    p = tmp_path / "raw" / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


def test_loaded_files_are_filed_in_sures_statement_inbox(tmp_path):
    raw_file(tmp_path, "simplii/2026/chequing__2026-11-02_2026-11-03.csv", CHEQUING)
    client = StubSure()
    Loader(CONFIG, tmp_path / "raw", tmp_path / "normalized", tmp_path / "review", client).run()

    assert len(client.posted) == 2
    assert client.statements == [("acct-chequing", "chequing__2026-11-02_2026-11-03.csv")]


def test_no_statement_upload_unless_configured(tmp_path):
    raw_file(tmp_path, "simplii/2026/chequing__2026-11-02_2026-11-03.csv", CHEQUING)
    client = StubSure()
    config = dict(CONFIG, statements={"upload": False})
    Loader(config, tmp_path / "raw", tmp_path / "normalized", tmp_path / "review", client).run()

    assert client.posted and client.statements == []


def test_sure_importer_csv_sends_only_new_selected_rows(tmp_path):
    raw_file(tmp_path, "broker/2026/cash__2026-11-01_2026-11-01.csv", BROKER)
    client = StubSure()
    stats = Loader(CONFIG, tmp_path / "raw", tmp_path / "normalized", tmp_path / "review", client).run()

    assert stats.created == 1
    sent = client.imports[0]
    assert (sent["kind"], sent["account_id"], sent["publish"]) == ("TransactionImport", "acct-broker", True)
    assert sent["columns"]["date_col_label"] == "Date"
    assert "Pending thing" not in sent["csv"] and "Deposit" in sent["csv"]
    assert client.statements == [("acct-broker", "cash__2026-11-01_2026-11-01.csv")]

    # A later download repeats the first row and adds one: only the new row goes.
    raw_file(tmp_path, "broker/2026/cash__2026-11-01_2026-11-05.csv", BROKER + "2026-11-05,Dividend,1.00,Completed\n")
    client2 = StubSure()
    Loader(CONFIG, tmp_path / "raw", tmp_path / "normalized", tmp_path / "review", client2).run()
    assert len(client2.imports) == 1
    body = client2.imports[0]["csv"].splitlines()
    assert body == ["Date,Description,Amount,Status", "2026-11-05,Dividend,1.00,Completed"]


def test_a_failed_sure_import_is_retried_with_the_same_rows(tmp_path):
    raw_file(tmp_path, "broker/2026/cash__2026-11-01_2026-11-01.csv", BROKER)

    class Failing(StubSure):
        def create_import(self, **kwargs):
            raise RuntimeError("Sure is down")

    stats = Loader(CONFIG, tmp_path / "raw", tmp_path / "normalized", tmp_path / "review", Failing()).run()
    assert stats.errors and stats.created == 0

    client = StubSure()
    Loader(CONFIG, tmp_path / "raw", tmp_path / "normalized", tmp_path / "review", client).run()
    assert len(client.imports) == 1 and "Deposit" in client.imports[0]["csv"]


def test_sure_csv_helpers():
    assert sure_csv.iso_date("11/30/2026") == "2026-11-30"
    assert sure_csv.iso_date("2026-11-30T10:00:00") == "2026-11-30"
    assert sure_csv.iso_date("soon") is None
    rows = [{"Status": "Completed", "Kind": "fee"}, {"Status": "Completed", "Kind": "buy"}, {"Status": "Pending", "Kind": "buy"}]
    assert sure_csv.select(rows, {"only": {"Status": "Completed"}, "skip": {"Kind": ["fee"]}}) == [rows[1]]


def test_parsed_helpers_cover_trades_and_balances():
    from ingest.intake import covered_dates
    from ingest.parsers import BalanceUpdate

    parsed = Parsed(balance=BalanceUpdate("x", "2026-10-31", Decimal("1"), "f"))
    assert covered_dates(parsed) == ["2026-10-31"]
