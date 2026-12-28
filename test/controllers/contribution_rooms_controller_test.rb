require "test_helper"

class ContributionRoomsControllerTest < ActionDispatch::IntegrationTest
  include EntriesTestHelper

  setup do
    @user = users(:family_admin)
    @family = @user.family
    sign_in @user
    @tfsa = @family.accounts.create!(owner: @user, name: "My TFSA", balance: 0, currency: "CAD", accountable: Investment.new(subtype: "tfsa"))
  end

  test "asks for CRA's figure before there is one" do
    get contribution_room_path

    assert_response :ok
    assert_select "#contribution_room_tfsa", text: /#{Regexp.escape(I18n.t("contribution_rooms.kind.setup_title"))}/
  end

  test "shows the room left once a figure is entered" do
    @family.contribution_room_figures.create!(user: @user, kind: "tfsa", tax_year: Date.current.year, room: 7_000)
    create_transaction(account: @tfsa, amount: -2_000, currency: "CAD", name: "Deposit")

    get contribution_room_path

    assert_response :ok
    assert_select "#contribution_room_tfsa", text: /\$5,000\.00/
  end

  test "shows an empty state without registered accounts" do
    @tfsa.destroy!

    get contribution_room_path

    assert_response :ok
    assert_select "h3, p", text: I18n.t("contribution_rooms.show.empty_title")
  end

  test "saves a figure, replacing that year's" do
    assert_difference -> { @family.contribution_room_figures.count }, 1 do
      post contribution_room_figures_path, params: { contribution_room_figure: { kind: "tfsa", tax_year: 2026, room: 7_000 } }
    end
    assert_no_difference -> { @family.contribution_room_figures.count } do
      post contribution_room_figures_path, params: { contribution_room_figure: { kind: "tfsa", tax_year: 2026, room: 6_500 } }
    end

    assert_redirected_to contribution_room_path(year: 2026)
    assert_equal 6_500, @family.contribution_room_figures.find_by!(kind: "tfsa", tax_year: 2026).room
  end

  test "an invalid figure comes back with the error" do
    post contribution_room_figures_path, params: { contribution_room_figure: { kind: "tfsa", tax_year: 2026 } }

    assert_redirected_to contribution_room_path(year: 2026)
    assert_equal I18n.t("activerecord.errors.models.contribution_room_figure.attributes.base.blank_figures"), flash[:alert]
  end

  test "deletes only the person's own figures" do
    mine = @family.contribution_room_figures.create!(user: @user, kind: "tfsa", tax_year: 2026, room: 1)
    theirs = @family.contribution_room_figures.create!(user: users(:family_member), kind: "tfsa", tax_year: 2026, room: 1)

    delete contribution_room_figure_path(theirs)
    assert_response :not_found

    delete contribution_room_figure_path(mine)
    assert_not ContributionRoomFigure.exists?(mine.id)
  end

  test "marks how a transaction counts, and back to automatic" do
    entry = create_transaction(account: @tfsa, amount: -2_000, currency: "CAD")

    patch contribution_room_entry_path(entry, count: "exclude", year: 2026)
    assert_redirected_to contribution_room_path(year: 2026)
    assert_equal "exclude", entry.entryable.reload.extra[ContributionRoom::OVERRIDE_KEY]

    patch contribution_room_entry_path(entry, year: 2026)
    assert_not entry.entryable.reload.extra.key?(ContributionRoom::OVERRIDE_KEY)
  end

  test "cannot mark a transaction on someone else's account" do
    theirs = @family.accounts.create!(owner: users(:family_member), name: "Their TFSA", balance: 0, currency: "CAD",
      accountable: Investment.new(subtype: "tfsa"))
    entry = create_transaction(account: theirs, amount: -2_000, currency: "CAD")

    patch contribution_room_entry_path(entry, count: "exclude")

    assert_response :not_found
    assert_nil entry.entryable.reload.extra&.dig(ContributionRoom::OVERRIDE_KEY)
  end
end
