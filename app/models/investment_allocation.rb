# How a set of investment accounts splits today: by sector, holding, asset
# class or account. Each part is a holding's value, or an account's cash, in
# the family's currency, so the weights are shares of one total.
#
# By sector, a fund with sector weights (Security::SectorWeight) is looked
# through: its value is divided across its sectors in proportion to their
# weights. A security without a sector, and a fund without weights, counts as
# unclassified rather than being guessed at.
class InvestmentAllocation
  GROUPINGS = %w[sector holding asset_class account].freeze

  Slice = Data.define(:key, :name, :amount, :weight, :color)
  Part = Data.define(:key, :name, :amount)

  CASH_COLOR = "#61c9ea".freeze
  PALETTE = (Category::COLORS - [ CASH_COLOR ]).freeze

  attr_reader :family, :accounts

  def initialize(family, accounts:)
    @family = family
    @accounts = accounts.to_a
  end

  def currency
    family.primary_currency_code
  end

  def total
    @total ||= positions.sum(&:amount)
  end

  # Holdings or cash whose currency has no rate to the family's on file. They
  # are left out of every grouping, so the page can say so.
  def unconverted_count
    positions && @unconverted_count
  end

  def slices(grouping)
    parts = case grouping.to_s
    when "holding" then positions.map { |p| holding_part(p) }
    when "asset_class" then positions.map { |p| asset_class_part(p) }
    when "account" then positions.map { |p| Part.new("account:#{p.account.id}", p.account.name.strip, p.amount) }
    else positions.flat_map { |p| sector_parts(p) }
    end

    grouped = parts.group_by(&:key).map { |key, ps| [ key, ps.first.name, ps.sum(&:amount) ] }
                   .reject { |_, _, amount| amount.zero? }
                   .sort_by { |key, name, amount| [ special_rank(key), -amount, name ] }

    palette = PALETTE.cycle
    grouped.map do |key, name, amount|
      color = key == "cash" ? CASH_COLOR : (key == "unclassified" ? Category::UNCATEGORIZED_COLOR : palette.next)
      Slice.new(key:, name:, amount:, weight: total.zero? ? 0 : (amount / total * 100), color:)
    end
  end

  private
    Position = Data.define(:account, :security, :amount)

    def positions
      @positions ||= begin
        @unconverted_count = 0
        accounts.flat_map do |account|
          holdings = account.current_holdings.includes(security: :sector_weights).map do |holding|
            amount = converted(holding.amount_money)
            Position.new(account, holding.security, amount) if amount
          end
          cash = converted(account.cash_balance_money) unless account.cash_balance.to_d.zero?
          holdings.compact + (cash ? [ Position.new(account, nil, cash) ] : [])
        end
      end
    end

    def converted(money)
      money.exchange_to(currency).amount
    rescue Money::ConversionError
      @unconverted_count += 1
      nil
    end

    def holding_part(position)
      return cash_part(position) unless position.security

      security = position.security
      Part.new("security:#{security.id}", security.name.presence || security.ticker, position.amount)
    end

    def asset_class_part(position)
      return cash_part(position) unless position.security

      asset_class = position.security.asset_class
      return unclassified_part(position) if asset_class.blank?

      Part.new("asset_class:#{asset_class}", I18n.t("investment_allocation.asset_classes.#{asset_class}", default: asset_class.humanize), position.amount)
    end

    def sector_parts(position)
      return [ cash_part(position) ] unless position.security

      security = position.security
      weights = security.sector_weights.reject { |w| w.weight.zero? }
      weight_sum = weights.sum(&:weight)

      if weight_sum.positive?
        weights.map { |w| sector_part(w.sector, position.amount * w.weight / weight_sum) }
      elsif security.sector.present?
        [ sector_part(security.sector, position.amount) ]
      else
        [ unclassified_part(position) ]
      end
    end

    def sector_part(sector, amount)
      Part.new("sector:#{sector.downcase}", sector, amount)
    end

    def cash_part(position)
      Part.new("cash", I18n.t("investment_allocation.cash"), position.amount)
    end

    def unclassified_part(position)
      Part.new("unclassified", I18n.t("investment_allocation.unclassified"), position.amount)
    end

    # Real groups first by size; cash, then unclassified, at the end.
    def special_rank(key)
      { "cash" => 1, "unclassified" => 2 }.fetch(key, 0)
    end
end
