require "test_helper"

class Holding::MarketCostTrendTest < ActiveSupport::TestCase
  include EntriesTestHelper

  setup do
    @account = families(:empty).accounts.create!(name: "Plan", balance: 0, cash_balance: 0, currency: "USD", accountable: Investment.new)
    @security = Security.create!(ticker: "PLAN", name: "Plan Co")
  end

  test "measures the gain against market value where a buy records one" do
    buy(10, 34, market: 40, date: 3.days.ago.to_date)
    buy(20, 35, market: 42, date: 2.days.ago.to_date)
    holding = hold(30, price: 50)

    assert_equal Money.new(1500, "USD"), holding.market_cost_trend.current
    assert_equal Money.new(10 * 40 + 20 * 42, "USD"), holding.market_cost_trend.previous
  end

  test "uses the price paid for buys without a market price" do
    buy(10, 34, market: 40, date: 3.days.ago.to_date)
    buy(1, 45, date: 2.days.ago.to_date)
    holding = hold(11, price: 50)

    assert_equal Money.new(10 * 40 + 45, "USD"), holding.market_cost_trend.previous
  end

  test "relieves sales at the running average, as the cost basis does" do
    buy(10, 34, market: 40, date: 3.days.ago.to_date)
    buy(10, 30, market: 36, date: 2.days.ago.to_date)
    create_trade(@security, account: @account, qty: -5, price: 50, date: 1.day.ago.to_date)
    holding = hold(15, price: 50)

    assert_equal Money.new(15 * 38, "USD"), holding.market_cost_trend.previous
  end

  test "follows a split" do
    buy(10, 34, market: 40, date: 3.days.ago.to_date)
    @security.splits.create!(ex_date: 2.days.ago.to_date, numerator: 2, denominator: 1, source: "manual")
    holding = hold(20, price: 25)

    assert_equal Money.new(400, "USD"), holding.market_cost_trend.previous
  end

  test "is nil without any market price, or when the trades don't explain the holding" do
    buy(10, 34, date: 3.days.ago.to_date)
    assert_nil hold(10, price: 50).market_cost_trend

    @account.trades.first.update!(market_price: 40)
    assert_nil hold(12, price: 50, date: Date.current).market_cost_trend
  end

  test "is nil when a trade is in another currency" do
    buy(10, 34, market: 40, date: 3.days.ago.to_date)
    create_trade(@security, account: @account, qty: 1, price: 30, date: 2.days.ago.to_date, currency: "EUR")
    assert_nil hold(11, price: 50).market_cost_trend
  end

  test "a market price must be a positive number" do
    trade = buy(1, 10, date: 1.day.ago.to_date).trade
    trade.extra = trade.extra.merge("market_price" => "-1")
    assert_not trade.valid?
    trade.market_price = nil
    assert trade.valid?
  end

  private
    def buy(qty, price, date:, market: nil)
      entry = create_trade(@security, account: @account, qty: qty, price: price, date: date)
      entry.trade.update!(market_price: market) if market
      entry
    end

    def hold(qty, price:, date: Date.current)
      @account.holdings.where(security: @security, date: date).destroy_all
      @account.holdings.create!(security: @security, date: date, qty: qty, price: price, amount: qty * price, currency: "USD")
    end
end
