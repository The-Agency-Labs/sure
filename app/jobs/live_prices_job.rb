# Keeps investment accounts' prices current through the trading day. On its
# schedule it does nothing outside market hours; given account ids (an
# account's refresh) it runs straight away, whatever the time.
class LivePricesJob < ApplicationJob
  queue_as :scheduled

  def perform(account_ids = nil)
    return if Rails.env.development?

    if account_ids.nil?
      return unless LivePrices.market_open?

      accounts = Account.visible.where(id: Holding.select(:account_id)).to_a
    else
      accounts = Account.where(id: account_ids).to_a
    end

    LivePrices.new(accounts).refresh
  end
end
