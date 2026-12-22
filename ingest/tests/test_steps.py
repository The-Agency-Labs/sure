from pathlib import Path

import pytest


def test_camel_case_money_paths_are_blocked():
    from ingest.steps import Allowlist

    al = Allowlist.parse({"navigation": ["^https://bank/"], "post": [r"^https://bank/api/"]})
    for name in ("emtTransfer", "addPayee", "billPayment", "sendMoney", "interacEtransfer"):
        assert al.decide(f"https://bank/api/{name}", "POST", False) .startswith("blocked pattern"), name
    for name in ("otvcValidation", "sessions", "accountTransactions", "downloadTransactions"):
        assert al.decide(f"https://bank/api/{name}", "POST", False) == "allow", name


def test_account_ref_keeps_last_four_digits_and_drops_balances():
    from ingest.steps import account_ref

    assert account_ref("No Fee Chequing Account 12345-67890 $15.00") == "no-fee-chequing-account-7890"
    assert account_ref("Cash Back Visa* Card 4111 1111 1111 1234 $0.00") == "cash-back-visa-card-1234"
    assert account_ref("No Fee Chequing Account 12345-67890 $1,015.27") == "no-fee-chequing-account-7890"
    assert account_ref("Visa ending 9911") == "visa-ending-9911"
    assert account_ref("Savings") == "savings"


def test_exempt_lets_one_post_past_the_money_words_and_nothing_else():
    from ingest.steps import Allowlist, ScriptError

    base = "https://services.example.com/api/gw/v1/abc123/client/content/journey/"
    al = Allowlist.parse({
        "navigation": ["^https://www\\.example\\.com/"],
        "hosts": ["services.example.com"],
        "post": ["^https://services\\.example\\.com/api/gw/"],
        "exempt": ["^https://services\\.example\\.com/api/gw/[^/?#]+/[^/?#]+/client/content/journey/[^/?#]+(\\?[^#]*)?$"],
    })
    assert al.decide(base + "withdrawal", "POST", False) == "allow"
    assert al.decide(base + "withdrawal", "GET", False).startswith("blocked pattern")
    assert al.decide(base + "withdrawal", "GET", True).startswith("blocked pattern")
    assert al.decide("https://services.example.com/api/gw/v1/abc123/client/withdrawal", "POST", False) == "blocked pattern (withdrawal)"
    assert al.decide(base + "a/withdrawal", "POST", False).startswith("blocked pattern")
    with pytest.raises(ScriptError):
        Allowlist.parse({"navigation": ["^https://x/"], "exempt": ["withdrawal"]})


def test_form_posts_that_load_a_page_need_the_post_list_too():
    from ingest.steps import Allowlist

    al = Allowlist.parse({
        "navigation": ["^https://bank/(login|settings)$"],
        "hosts": ["bank"],
        "post": ["^https://bank/(login|export)$"],
    })
    assert al.decide("https://bank/login", "POST", True) == "allow"
    assert al.decide("https://bank/settings", "GET", True) == "allow"
    assert al.decide("https://bank/settings", "POST", True) == "POST not allowlisted"
    assert al.decide("https://bank/export", "POST", True) == "navigation not allowlisted"


def test_simplii_file_download_is_allowed_by_get_or_post():
    from ingest.steps import Script

    al = Script.load(Path(__file__).parents[1] / "banks/simplii.json").allowlist
    url = "https://online.simplii.com/ebm-ai/api/v1/json/downloadTransactions/file/abc123"
    assert [al.decide(url, m, True) for m in ("GET", "POST")] == ["allow", "allow"]
