# Re-fetches today's prices for what investment accounts hold now, and today's
# exchange rates those accounts need, then re-syncs them so balances and
# returns move with the market. Today's price is provisional, so a fetch during
# market hours replaces it with the latest one (Security::Price::Importer).
#
# Runs every 15 minutes in market hours (LivePricesJob, config/schedule.yml)
# and on demand when an account is refreshed. Each security and currency pair
# is fetched once per run, however many accounts hold it.
class LivePrices
  # Far enough back to cover a weekend or holiday since the last close.
  LOOKBACK = 3.days
  MARKET_TIME_ZONE = "America/New_York"
  # 09:30 to 16:15: the open to just after the close, so the closing price lands.
  MARKET_MINUTES = (9 * 60 + 30)..(16 * 60 + 15)

  def self.market_open?(time = Time.current)
    local = time.in_time_zone(MARKET_TIME_ZONE)
    !local.saturday? && !local.sunday? && MARKET_MINUTES.cover?(local.hour * 60 + local.min)
  end

  def initialize(accounts)
    @accounts = accounts.select(&:supports_trades?)
  end

  def refresh
    return if accounts.empty?

    refresh_prices if Security.provider
    refresh_rates if ExchangeRate.provider
    accounts.each(&:sync_later)
  end

  private
    attr_reader :accounts

    def held
      @held ||= accounts.index_with { |account| account.current_holdings.to_a }
    end

    def refresh_prices
      Security.online.where(id: held.values.flatten.map(&:security_id).uniq).find_each do |security|
        security.import_provider_prices(start_date: start_date, end_date: Date.current, clear_cache: true)
      rescue StandardError => e
        # One security's provider failing must not stop the others.
        Rails.logger.warn("LivePrices: #{security.ticker}: #{e.class}: #{e.message}")
      end
    end

    def refresh_rates
      rate_pairs.each do |from, to|
        ExchangeRate.import_provider_rates(from: from, to: to, start_date: start_date, end_date: Date.current, clear_cache: true)
      rescue StandardError => e
        Rails.logger.warn("LivePrices: #{from}/#{to}: #{e.class}: #{e.message}")
      end
    end

    # A security priced in another currency converts into the account's, and the
    # account into the family's, as in Account::MarketDataImporter#import_exchange_rates.
    # Holdings are stored in the account's currency, so the price's currency is
    # the one to look at.
    def rate_pairs
      held.flat_map do |account, holdings|
        price_currencies = Security::Price.where(security_id: holdings.map(&:security_id), date: start_date..)
                                          .where.not(currency: account.currency).distinct.pluck(:currency)
        pairs = price_currencies.map { |currency| [ currency, account.currency ] }
        pairs << [ account.currency, account.family.primary_currency_code ]
        pairs.reject { |from, to| from == to }
      end.uniq
    end

    def start_date
      Date.current - LOOKBACK
    end
end
