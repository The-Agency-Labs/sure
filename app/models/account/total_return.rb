# An investment account's all-time return on what it holds now: market value
# against cost, summed over the holdings whose cost is known, as the dashboard's
# InvestmentStatement#unrealized_gains_trend does for the family. The chart's
# change line is a different figure: it is the balance's change over a period,
# so money paid in counts as growth.
class Account::TotalReturn
  def initialize(account)
    @account = account
  end

  # Against the price paid.
  def trend
    return @trend if defined?(@trend)

    @trend = sum { |holding| holding.trend }
  end

  # Against market value where a buy records one (Holding#market_cost_trend) and
  # the price paid elsewhere. Nil unless some holding has a market price, so
  # accounts without discounted purchases show only #trend.
  def market_cost_trend
    return @market_cost_trend if defined?(@market_cost_trend)

    @market_cost_trend = holdings.any?(&:market_cost_trend) ? sum { |holding| holding.market_cost_trend || holding.trend } : nil
  end

  private
    attr_reader :account

    def holdings
      @holdings ||= account.current_holdings.includes(:security).to_a
    end

    # Nil when no holding has a known cost, or when one can't be converted to
    # the account's currency (a partial sum would look complete and not be).
    def sum
      current = previous = Money.new(0, account.currency)
      counted = false
      holdings.each do |holding|
        trend = yield(holding)
        next unless trend

        current += trend.current.exchange_to(account.currency)
        previous += trend.previous.exchange_to(account.currency)
        counted = true
      end
      counted ? Trend.new(current: current, previous: previous) : nil
    rescue Money::ConversionError
      nil
    end
end
