require "test_helper"

class InvestmentAllocationTest < ActiveSupport::TestCase
  setup do
    @family = families(:dylan_family)
    @family.update!(currency: "USD")
    @account = accounts(:investment)
    @account.holdings.delete_all
    @aapl = securities(:aapl)
    @msft = securities(:msft)
    @account.update!(cash_balance: 1000)
  end

  test "weights are shares of holdings plus cash" do
    hold(@aapl, 3000)
    hold(@msft, 6000)

    slices = allocation.slices(:holding)

    assert_equal [ "Microsoft", "Apple", "Cash" ], slices.map(&:name)
    assert_equal [ 60, 30, 10 ], slices.map { |s| s.weight.round(6) }
    assert_equal 10000, allocation.total
  end

  test "a fund with sector weights is split across them in proportion" do
    @msft.update!(sector: "Technology")
    @aapl.sector_weights.create!(sector: "Technology", weight: 30)
    @aapl.sector_weights.create!(sector: "Health Care", weight: 15)
    hold(@aapl, 6000)
    hold(@msft, 3000)

    slices = allocation.slices(:sector).index_by(&:name)

    assert_equal 7000, slices["Technology"].amount
    assert_equal 2000, slices["Health Care"].amount
    assert_equal 1000, slices["Cash"].amount
  end

  test "a security with no sector or weights is unclassified, after cash" do
    hold(@aapl, 9000)

    assert_equal [ "Cash", "Unclassified" ], allocation.slices(:sector).map(&:name)
  end

  test "asset class uses the security's class" do
    @aapl.update!(asset_class: "equity")
    hold(@aapl, 9000)

    assert_equal [ "Equity", "Cash" ], allocation.slices(:asset_class).map(&:name)
  end

  test "groups by account" do
    hold(@aapl, 9000)

    slices = allocation.slices(:account)

    assert_equal [ @account.name ], slices.map(&:name)
    assert_equal 100, slices.first.weight
  end

  test "a holding in a currency with no rate is left out and counted" do
    @account.update!(cash_balance: 0)
    hold(@aapl, 9000)
    Money.any_instance.stubs(:exchange_to).raises(Money::ConversionError.new(from_currency: "USD", to_currency: "USD", date: Date.current))

    assert_empty allocation.slices(:holding)
    assert_equal 1, allocation.unconverted_count
  end

  private
    def allocation
      @allocation ||= InvestmentAllocation.new(@family, accounts: [ @account ])
    end

    def hold(security, amount)
      @account.holdings.create!(security:, date: Date.current, qty: 1, price: amount, amount:, currency: "USD")
    end
end
