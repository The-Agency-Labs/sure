require "test_helper"

class ContributionRoomTest < ActiveSupport::TestCase
  include EntriesTestHelper

  setup do
    @family = families(:dylan_family)
    @user = users(:family_admin)
    @bank = @family.accounts.create!(owner: @user, name: "Chequing", balance: 0, currency: "CAD", accountable: Depository.new)
  end

  test "nothing to roll forward without a figure" do
    registered("tfsa")

    assert_empty room.years("tfsa")
    assert_nil room.year("tfsa", 2026)
  end

  test "TFSA withdrawals come back the next January with the new limit" do
    tfsa = registered("tfsa")
    figure("tfsa", 2025, room: 20_000)
    deposit(tfsa, 5_000, Date.new(2025, 3, 1))
    withdraw(tfsa, 1_000, Date.new(2025, 8, 1))
    deposit(tfsa, 3_000, Date.new(2026, 2, 1))

    y2025 = room.year("tfsa", 2025)
    assert_equal 15_000, y2025.left
    assert_equal 23_000, y2025.next_room # 20,000 - 5,000 + 1,000 + 7,000

    y2026 = room.year("tfsa", 2026)
    assert_equal 23_000, y2026.room
    assert_equal 20_000, y2026.left
    assert_not y2026.room_entered
  end

  test "a later figure replaces the rolled-forward room" do
    tfsa = registered("tfsa")
    figure("tfsa", 2025, room: 20_000)
    figure("tfsa", 2026, room: 25_500)
    deposit(tfsa, 5_000, Date.new(2025, 3, 1))

    assert_equal 25_500, room.year("tfsa", 2026).room
    assert room.year("tfsa", 2026).room_entered
  end

  test "transfers between two of the person's TFSAs are not contributions" do
    tfsa = registered("tfsa")
    other_tfsa = registered("tfsa", name: "Second TFSA")
    figure("tfsa", 2026, room: 10_000)
    create_transfer(from_account: other_tfsa, to_account: tfsa, amount: 4_000, date: Date.new(2026, 4, 1), currency: "CAD")
    create_transfer(from_account: @bank, to_account: tfsa, amount: 1_500, date: Date.new(2026, 5, 1), currency: "CAD")

    row = room.year("tfsa", 2026)
    assert_equal 1_500, row.contributed
    assert_equal 0, row.withdrawn
    assert_includes room.items("tfsa", 2026).map(&:reason), :direct_transfer
  end

  test "investment income and fees are not counted, unless marked" do
    tfsa = registered("tfsa")
    figure("tfsa", 2026, room: 10_000)
    dividend = deposit(tfsa, 120, Date.new(2026, 3, 1), name: "Dividend VFV")
    withdraw(tfsa, 25, Date.new(2026, 3, 2), name: "Account fee")
    deposit(tfsa, 2_000, Date.new(2026, 3, 3), name: "Contribution")

    assert_equal 2_000, room.year("tfsa", 2026).contributed
    assert_equal 0, room.year("tfsa", 2026).withdrawn

    dividend.entryable.update!(extra: { ContributionRoom::OVERRIDE_KEY => "include" })
    assert_equal 2_120, room.year("tfsa", 2026).contributed
  end

  test "a contribution marked as not counted is left out" do
    tfsa = registered("tfsa")
    figure("tfsa", 2026, room: 10_000)
    entry = deposit(tfsa, 2_000, Date.new(2026, 3, 3))
    entry.entryable.update!(extra: { ContributionRoom::OVERRIDE_KEY => "exclude" })

    assert_equal 0, room.year("tfsa", 2026).contributed
    assert_equal :marked, room.items("tfsa", 2026).first.reason
  end

  test "FHSA carries unused room forward up to the cap and stops at the lifetime limit" do
    fhsa = registered("fhsa")
    figure("fhsa", 2024, room: 8_000, lifetime_contributed: 0)
    deposit(fhsa, 3_000, Date.new(2024, 5, 1))
    deposit(fhsa, 13_000, Date.new(2025, 5, 1))

    assert_equal 13_000, room.year("fhsa", 2024).next_room # 8,000 + 5,000 carried
    assert_equal 8_000, room.year("fhsa", 2025).next_room  # nothing left to carry
    assert_equal 24_000, room.year("fhsa", 2026).lifetime_left

    figure("fhsa", 2026, room: 8_000, lifetime_contributed: 36_000)
    assert_equal 4_000, room.year("fhsa", 2026).next_room # 40,000 - 36,000
  end

  test "RRSP adds 18% of earned income and takes off the DCPP pension adjustment" do
    rrsp = registered("rrsp")
    dcpp = registered("dcpp")
    figure("rrsp", 2025, room: 10_000, earned_income: 100_000)
    deposit(rrsp, 4_000, Date.new(2025, 6, 1))
    deposit(dcpp, 6_000, Date.new(2025, 6, 15), name: "Contribution (Member)")

    row = room.year("rrsp", 2025)
    assert_equal 6_000, row.pension_adjustment
    assert row.pension_adjustment_estimated
    assert_not row.earned_income_estimated
    assert_equal 18_000, row.next_room # 10,000 - 4,000 + 18,000 - 6,000
  end

  test "RRSP earned income is estimated from deposits under income categories" do
    registered("rrsp")
    figure("rrsp", 2025, room: 0)
    salary = categories(:income)
    salary.update!(counts_as_income: true)
    create_transaction(account: @bank, amount: -50_000, currency: "CAD", date: Date.new(2025, 7, 1), category: salary)
    create_transaction(account: @bank, amount: -900, currency: "CAD", date: Date.new(2025, 7, 2)) # uncategorized

    row = room.year("rrsp", 2025)
    assert_equal 50_000, row.earned_income
    assert row.earned_income_estimated
    assert_equal 9_000, row.next_room
  end

  test "an RRSP contribution in the first 60 days can count for the year before" do
    rrsp = registered("rrsp")
    figure("rrsp", 2025, room: 10_000, earned_income: 0)
    entry = deposit(rrsp, 2_000, Date.new(2026, 2, 10))

    assert_equal 0, room.year("rrsp", 2025).contributed
    assert room.items("rrsp", 2026).first.prior_year_eligible?

    entry.entryable.update!(extra: { ContributionRoom::OVERRIDE_KEY => "prior_year" })
    assert_equal 2_000, room.year("rrsp", 2025).contributed
    assert_equal 0, room.year("rrsp", 2026).contributed
  end

  test "stops at a year whose limit is not configured" do
    registered("tfsa")
    figure("tfsa", 2026, room: 7_000)
    missing = ContributionRoom::LIMITS["tfsa"].keys.max + 1

    rows = ContributionRoom.new(@family, @user, today: Date.new(missing, 3, 1)).years("tfsa")
    assert_equal missing - 1, rows.last.year
    assert_nil rows.last.next_room
    assert_equal missing, rows.last.missing_limit
  end

  test "counts only accounts the person owns" do
    other_users_tfsa = registered("tfsa", owner: users(:family_member))
    figure("tfsa", 2026, room: 10_000)
    deposit(other_users_tfsa, 5_000, Date.new(2026, 3, 1))

    assert_equal 0, room.year("tfsa", 2026).contributed
  end

  private
    def room
      ContributionRoom.new(@family, @user, today: Date.new(2026, 12, 1))
    end

    def registered(subtype, name: subtype.upcase, owner: @user)
      @family.accounts.create!(owner:, name:, balance: 0, currency: "CAD", accountable: Investment.new(subtype:))
    end

    def figure(kind, year, **figures)
      @family.contribution_room_figures.create!(user: @user, kind:, tax_year: year, **figures)
    end

    def deposit(account, amount, date, name: "Deposit")
      create_transaction(account:, amount: -amount, currency: "CAD", date:, name:)
    end

    def withdraw(account, amount, date, name: "Withdrawal")
      create_transaction(account:, amount:, currency: "CAD", date:, name:)
    end
end
