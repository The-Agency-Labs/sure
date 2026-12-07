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
