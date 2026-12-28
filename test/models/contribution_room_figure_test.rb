require "test_helper"

class ContributionRoomFigureTest < ActiveSupport::TestCase
  setup do
    @family = families(:dylan_family)
    @user = users(:family_admin)
  end

  test "needs at least one figure" do
    figure = @family.contribution_room_figures.new(user: @user, kind: "tfsa", tax_year: 2026)

    assert_not figure.valid?
    assert_includes figure.errors.details[:base], { error: :blank_figures }
  end

  test "drops the figures its kind does not use" do
    figure = @family.contribution_room_figures.create!(user: @user, kind: "tfsa", tax_year: 2026,
      room: 7_000, earned_income: 90_000, lifetime_contributed: 1_000)

    assert_nil figure.earned_income
    assert_nil figure.lifetime_contributed
  end

  test "one figure per person, kind and year" do
    @family.contribution_room_figures.create!(user: @user, kind: "rrsp", tax_year: 2026, room: 1)
    duplicate = @family.contribution_room_figures.new(user: @user, kind: "rrsp", tax_year: 2026, room: 2)

    assert_not duplicate.valid?
    assert duplicate.errors.of_kind?(:tax_year, :taken)
  end

  test "allows an over-contributed room but not a negative income" do
    assert @family.contribution_room_figures.new(user: @user, kind: "tfsa", tax_year: 2026, room: -500).valid?
    assert_not @family.contribution_room_figures.new(user: @user, kind: "rrsp", tax_year: 2026, earned_income: -1).valid?
  end

  test "rejects an unknown kind and a user from another family" do
    assert_not @family.contribution_room_figures.new(user: @user, kind: "resp", tax_year: 2026, room: 1).valid?
    assert_not @family.contribution_room_figures.new(user: users(:empty), kind: "tfsa", tax_year: 2026, room: 1).valid?
  end
end
