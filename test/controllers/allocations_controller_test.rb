require "test_helper"

class AllocationsControllerTest < ActionDispatch::IntegrationTest
  setup do
    sign_in users(:family_admin)
  end

  test "shows the sector allocation by default" do
    get allocation_url

    assert_response :success
    assert_select "h1", text: I18n.t("allocations.show.title")
    assert_select ".segmented-control__segment--active", text: I18n.t("allocations.show.groupings.sector")
  end

  test "groups by holding for one account" do
    account = accounts(:investment)

    get allocation_url(by: "holding", account_id: account.id)

    assert_response :success
    assert_select ".segmented-control__segment--active", text: I18n.t("allocations.show.groupings.holding")
    assert_select ".segmented-control__segment--active", text: account.name
  end

  test "ignores an unknown grouping and an account outside the family" do
    get allocation_url(by: "nonsense", account_id: accounts(:investment).id.succ)

    assert_response :success
    assert_select ".segmented-control__segment--active", text: I18n.t("allocations.show.groupings.sector")
    assert_select ".segmented-control__segment--active", text: I18n.t("allocations.show.all_accounts")
  end
end
