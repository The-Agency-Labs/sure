require "test_helper"

class LivePricesTest < ActiveSupport::TestCase
  setup do
    @family = families(:empty)
    @plan = @family.accounts.create!(name: "Plan", balance: 0, cash_balance: 0, currency: "USD", accountable: Investment.new)
    @rrsp = @family.accounts.create!(name: "RRSP", balance: 0, cash_balance: 0, currency: @family.primary_currency_code, accountable: Investment.new)
    @bax = Security.create!(ticker: "LIVEA", name: "Live A")
    @fund = Security.create!(ticker: "LIVEB", name: "Live B", offline: true)
    hold(@plan, @bax, "USD")
    hold(@rrsp, @bax, "USD")
    hold(@rrsp, @fund, @family.primary_currency_code)
    Security.stubs(:provider).returns(mock)
    ExchangeRate.stubs(:provider).returns(mock)
    Account.any_instance.stubs(:sync_later)
  end

  test "market hours are 09:30 to 16:15 in New York, weekdays" do
    ny = ActiveSupport::TimeZone["America/New_York"]
    assert LivePrices.market_open?(ny.local(2026, 12, 7, 9, 30))
    assert LivePrices.market_open?(ny.local(2026, 12, 7, 16, 15))
    assert_not LivePrices.market_open?(ny.local(2026, 12, 7, 9, 29))
    assert_not LivePrices.market_open?(ny.local(2026, 12, 7, 16, 16))
    assert_not LivePrices.market_open?(ny.local(2026, 12, 5, 12, 0))   # Saturday
  end

  test "fetches each held online security once, forcing today's price" do
    Security.any_instance.expects(:import_provider_prices)
      .with(start_date: Date.current - LivePrices::LOOKBACK, end_date: Date.current, clear_cache: true)
      .once   # held twice, offline fund skipped
    ExchangeRate.stubs(:import_provider_rates)

    LivePrices.new([ @plan, @rrsp ]).refresh
  end

  test "fetches the exchange rates the accounts convert through, forcing today's" do
    euro = @family.accounts.create!(name: "Euro", balance: 0, cash_balance: 0, currency: "EUR", accountable: Investment.new)
    hold(euro, @bax, "EUR")
    Security::Price.create!(security: @bax, date: Date.current, price: 10, currency: "USD")   # priced in dollars
    Security.any_instance.stubs(:import_provider_prices)
    pairs = []
    ExchangeRate.stubs(:import_provider_rates).with { |**args| pairs << [ args[:from], args[:to], args[:clear_cache] ] }

    LivePrices.new([ euro ]).refresh

    assert_includes pairs, [ "USD", "EUR", true ]                                   # price -> account
    assert_includes pairs, [ "EUR", @family.primary_currency_code, true ] unless @family.primary_currency_code == "EUR"
    assert_equal pairs.uniq, pairs                                                   # each pair once
  end

  test "one failing security doesn't stop the rest, and accounts are synced" do
    other = Security.create!(ticker: "LIVEC", name: "Live C")
    hold(@plan, other, "USD")
    calls = 0
    Security.any_instance.stubs(:import_provider_prices).with { calls += 1; raise "provider down" if calls == 1; true }
    ExchangeRate.stubs(:import_provider_rates)
    Account.any_instance.unstub(:sync_later)
    Account.any_instance.expects(:sync_later).twice

    LivePrices.new([ @plan, @rrsp ]).refresh
    assert_equal 2, calls
  end

  test "ignores accounts that hold no securities" do
    checking = accounts(:depository)
    Security.any_instance.expects(:import_provider_prices).never
    LivePrices.new([ checking ]).refresh
  end

  private
    def hold(account, security, currency)
      account.holdings.create!(security: security, date: Date.current, qty: 1, price: 10, amount: 10, currency: currency)
    end
end
