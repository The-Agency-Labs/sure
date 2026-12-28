# Canadian registered-account contribution room for one person: TFSA, RRSP and
# FHSA, rolled forward from the figures they copied from CRA
# (ContributionRoomFigure) through the money moving in and out of the
# investment accounts they own.
#
# Each kind starts from its earliest figure with a room; a later figure with a
# room replaces the rolled-forward one, so entering a new Notice of Assessment
# corrects any drift. From there, year by
# year:
#
# - TFSA: next year = room left + withdrawals (they come back on January 1)
#   + next year's limit.
# - FHSA: next year = the annual limit + unused room up to the carry-forward
#   cap, never past the lifetime limit. Withdrawals do not come back.
# - RRSP: next year = room left + min(18% of this year's earned income, next
#   year's dollar limit) - this year's pension adjustment. Earned income is the
#   person's figure, else an estimate from their deposits under income
#   categories (net pay, so it reads low). The pension adjustment is their
#   figure, else the year's DCPP contributions (a DC plan's adjustment is what
#   went into it).
#
# Money in is a contribution and money out a withdrawal, except: a transfer
# from or to another account of the same kind the person owns (a direct
# transfer), investment income (dividends, interest), fees, and anything the
# person marked otherwise (transaction extra "contribution_room": "exclude",
# "include", or "prior_year" for an RRSP contribution in the first 60 days of
# a year that counts for the year before). Trades are not counted: buys are
# paid from cash that was counted when it came in.
class ContributionRoom
  KINDS = %w[tfsa rrsp fhsa].freeze
  PENSION_SUBTYPE = "dcpp".freeze
  SUBTYPES = (KINDS + [ PENSION_SUBTYPE ]).freeze
  FIRST_YEAR = 2009
  CURRENCY = "CAD".freeze
  RRSP_PRIOR_YEAR_DAYS = 60

  OVERRIDE_KEY = "contribution_room".freeze
  OVERRIDES = %w[exclude include prior_year].freeze

  INCOME_NAME = /dividend|interest|distribution|reinvest|rebate|capital gain/i
  FEE_NAME = /\bfees?\b|commission|service charge/i

  LIMITS = YAML.safe_load_file(Rails.root.join("config/contribution_limits.yml")).freeze

  # One counted (or not counted) transaction on a registered account.
  # role: :contribution, :withdrawal or :ignored. reason: why it was ignored,
  # or :marked when the person chose how it counts.
  Item = Data.define(:entry, :kind, :role, :reason, :tax_year, :amount) do
    def counted? = role != :ignored
    def override = entry.entryable.extra.is_a?(Hash) ? entry.entryable.extra[OVERRIDE_KEY] : nil

    # An RRSP contribution early enough in its year to count for the year before.
    def prior_year_eligible?
      kind == "rrsp" && entry.amount.negative? && entry.date.yday <= RRSP_PRIOR_YEAR_DAYS
    end
  end

  # One kind's room for one year. room is the room on January 1; left is what
  # remains after this year's contributions. next_room is next January's room
  # (nil when next year's limit is not configured yet). The *_estimated flags
  # say a figure was worked out rather than entered.
  Year = Data.define(
    :kind, :year, :room, :room_entered, :contributed, :withdrawn, :next_room,
    :lifetime_contributed, :earned_income, :earned_income_estimated,
    :pension_adjustment, :pension_adjustment_estimated, :missing_limit
  ) do
    def left = room - contributed
    def over? = left.negative?

    def used_share
      return 0 unless room.positive?

      [ (contributed / room * 100).round, 100 ].min
    end

    def lifetime_left
      return nil if lifetime_contributed.nil?

      [ LIMITS.dig("fhsa", "lifetime") - lifetime_contributed - contributed, 0 ].max
    end
  end

  attr_reader :family, :user, :today

  def initialize(family, user, today: Date.current)
    @family = family
    @user = user
    @today = today
  end

  def accounts(kind)
    owned_accounts.select { |account| account.subtype == kind }
  end

  def kinds_held
    SUBTYPES.select { |kind| accounts(kind).any? }
  end

  # Years with a room, oldest first, from the kind's first figure to this year.
  def years(kind)
    @years ||= {}
    @years[kind] ||= roll_forward(kind)
  end

  def year(kind, year)
    years(kind).find { |row| row.year == year }
  end

  def figures(kind)
    all_figures.select { |figure| figure.kind == kind }
  end

  def figure(kind, year)
    figures(kind).find { |figure| figure.tax_year == year }
  end

  # Every transaction on the kind's accounts that belongs to the year, counted
  # or not, newest first.
  def items(kind, year)
    items_for(kind).select { |item| item.tax_year == year }.sort_by { |item| [ item.entry.date, item.entry.created_at ] }.reverse
  end

  def contributed(kind, year)
    sum(kind, year, :contribution)
  end

  def withdrawn(kind, year)
    sum(kind, year, :withdrawal)
  end

  # Money that went into the person's DCPP accounts in the year: the pension
  # adjustment their T4 will show, which lowers next year's RRSP room.
  def pension_contributions(year)
    contributed(PENSION_SUBTYPE, year)
  end

  # Deposits under income categories into the person's other accounts.
  def estimated_earned_income(year)
    @estimated_income ||= {}
    @estimated_income[year] ||= income_entries(year).sum { |entry| to_cad(entry).abs }
  end

  private
    def owned_accounts
      @owned_accounts ||= family.accounts.visible
        .where(owner: user, accountable_type: "Investment")
        .includes(:accountable).to_a
        .select { |account| SUBTYPES.include?(account.subtype) }
    end

    def all_figures
      @all_figures ||= family.contribution_room_figures.where(user: user).chronological.to_a
    end

    def roll_forward(kind)
      anchor = figures(kind).select { |figure| figure.room && figure.tax_year <= today.year }.min_by(&:tax_year)
      return [] if anchor.nil?

      rows = []
      room = anchor.room
      lifetime = kind == "fhsa" ? anchor.lifetime_contributed.to_d : nil

      (anchor.tax_year..today.year).each do |y|
        entered = figure(kind, y)
        room_entered = entered&.room.present?
        if room_entered
          room = entered.room
          lifetime = entered.lifetime_contributed if kind == "fhsa" && entered.lifetime_contributed
        end

        contributed = contributed(kind, y)
        withdrawn = withdrawn(kind, y)
        income, income_estimated, pa, pa_estimated = rrsp_inputs(y) if kind == "rrsp"
        next_room, missing = next_room(kind, y, room, contributed, withdrawn, lifetime, income, pa)

        rows << Year.new(
          kind:, year: y, room:, room_entered:, contributed:, withdrawn:, next_room:,
          lifetime_contributed: lifetime, earned_income: income, earned_income_estimated: income_estimated,
          pension_adjustment: pa, pension_adjustment_estimated: pa_estimated, missing_limit: missing
        )

        break if next_room.nil?

        room = next_room
        lifetime += contributed if lifetime
      end

      rows
    end

    def next_room(kind, year, room, contributed, withdrawn, lifetime, income, pa)
      case kind
      when "tfsa"
        limit = LIMITS.dig("tfsa", year + 1)
        return [ nil, year + 1 ] if limit.nil?

        [ room - contributed + withdrawn + limit, nil ]
      when "fhsa"
        fhsa = LIMITS["fhsa"]
        carried = (room - contributed).clamp(0, fhsa["carry_forward"])
        lifetime_left = fhsa["lifetime"] - lifetime - contributed
        [ [ fhsa["annual"] + carried, lifetime_left ].min.clamp(0, nil).to_d, nil ]
      when "rrsp"
        limit = LIMITS.dig("rrsp", year + 1)
        return [ nil, year + 1 ] if limit.nil?

        new_room = [ (income * LIMITS["rrsp_income_rate"].to_d).round(2), limit ].min
        [ room - contributed + new_room - pa, nil ]
      end
    end

    def rrsp_inputs(year)
      entered = figure("rrsp", year)
      income = entered&.earned_income
      pa = entered&.pension_adjustment
      [
        income || estimated_earned_income(year), income.nil?,
        pa || pension_contributions(year), pa.nil?
      ]
    end

    def sum(kind, year, role)
      items_for(kind).sum { |item| item.tax_year == year && item.role == role ? item.amount : 0 }.to_d
    end

    def items_for(kind)
      @items ||= {}
      @items[kind] ||= entries_for(accounts(kind)).map { |entry| classify(kind, entry) }
    end

    def entries_for(accounts)
      return [] if accounts.empty?

      Entry.where(account: accounts, entryable_type: "Transaction", excluded: false)
        .excluding_pending
        .where(date: ..today)
        .includes(:account, entryable: [
          { transfer_as_inflow: { outflow_transaction: { entry: { account: :accountable } } } },
          { transfer_as_outflow: { inflow_transaction: { entry: { account: :accountable } } } }
        ]).to_a
    end

    def classify(kind, entry)
      transaction = entry.entryable
      inflow = entry.amount.negative?
      override = transaction.extra.is_a?(Hash) ? transaction.extra[OVERRIDE_KEY] : nil
      role = inflow ? :contribution : :withdrawal
      tax_year = entry.date.year

      reason =
        if override == "exclude" then :marked
        elsif override.in?(%w[include prior_year]) then nil
        elsif entry.amount.zero? then :zero
        elsif direct_transfer?(kind, transaction) then :direct_transfer
        elsif inflow && entry.name.to_s.match?(INCOME_NAME) then :investment_income
        elsif !inflow && entry.name.to_s.match?(FEE_NAME) then :fee
        end

      tax_year -= 1 if override == "prior_year" && kind == "rrsp" && inflow && entry.date.yday <= RRSP_PRIOR_YEAR_DAYS
      reason = :marked if reason.nil? && override.present? && override != "exclude"
      role = :ignored if override == "exclude" || reason.in?(%i[zero direct_transfer investment_income fee])

      Item.new(entry:, kind:, role:, reason:, tax_year:, amount: to_cad(entry).abs)
    end

    def direct_transfer?(kind, transaction)
      other = transaction.transfer_as_inflow&.outflow_transaction || transaction.transfer_as_outflow&.inflow_transaction
      other_account = other&.entry&.account
      other_account.present? && other_account.owner_id == user.id && other_account.subtype == kind
    end

    def income_entries(year)
      income_categories = family.categories.where(counts_as_income: true).select(:id)
      Entry.joins(:account)
        .where(accounts: { family_id: family.id, owner_id: user.id })
        .where.not(account_id: owned_accounts.map(&:id))
        .where(entryable_type: "Transaction", excluded: false, date: Date.new(year).all_year)
        .where(entryable_id: Transaction
          .where.not(kind: Transaction::TRANSFER_KINDS)
          .where("transactions.category_id IN (:ids) OR transactions.category_id IN (SELECT id FROM categories WHERE parent_id IN (:ids))", ids: income_categories)
          .select(:id))
        .where("entries.amount < 0")
        .excluding_pending
        .to_a
    end

    def to_cad(entry)
      return entry.amount if entry.currency == CURRENCY

      entry.amount_money.exchange_to(CURRENCY, date: entry.date).amount
    rescue Money::ConversionError
      entry.amount
    end
end
