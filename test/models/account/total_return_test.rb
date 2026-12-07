require "test_helper"

class Account::TotalReturnTest < ActiveSupport::TestCase
  include EntriesTestHelper

  setup do
    @account = families(:empty).accounts.create!(name: "Plan", balance: 0, cash_balance: 0, currency: "USD", accountable: Investment.new)
    @plan = Security.create!(ticker: "PLAN", name: "Plan Co")
    @fund = Security.create!(ticker: "FUND", name: "Index Fund")
  end

  test "sums the holdings' returns against what was paid" do
    create_trade(@plan, account: @account, qty: 10, price: 34, date: 2.days.ago.to_date).trade.update!(market_price: 40)
    create_trade(@fund, account: @account, qty: 4, price: 100, date: 2.days.ago.to_date)
    hold(@plan, 10, 50)
    hold(@fund, 4, 110)

    total = Account::TotalReturn.new(@account)
    assert_equal Money.new(500 + 440, "USD"), total.trend.current
    assert_equal Money.new(340 + 400, "USD"), total.trend.previous
    # The fund has no market price: it counts at what was paid in both figures.
    assert_equal Money.new(400 + 400, "USD"), total.market_cost_trend.previous
  end

  test "has no market-cost figure without a market price" do
    create_trade(@fund, account: @account, qty: 4, price: 100, date: 2.days.ago.to_date)
    hold(@fund, 4, 110)

    total = Account::TotalReturn.new(@account)
    assert total.trend
    assert_nil total.market_cost_trend
  end

  test "is nil without holdings" do
    assert_nil Account::TotalReturn.new(@account).trend
  end

  private
    def hold(security, qty, price)
      @account.holdings.create!(security: security, date: Date.current, qty: qty, price: price, amount: qty * price, currency: "USD")
    end
end
