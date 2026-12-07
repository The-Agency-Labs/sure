require "test_helper"

class AccountsHelperTest < ActionView::TestCase
  setup do
    @user = users(:family_admin)
    Current.session = @user.sessions.create!
  end

  teardown { Current.session = nil }

  test "sidebar cache key changes with the account order" do
    @user.update!(default_account_order: "name_asc")
    name_key = sidebar_key

    @user.update!(default_account_order: "balance_desc")

    assert_not_equal name_key, sidebar_key
  end

  test "sidebar cache key changes when the manual order changes" do
    @user.update!(default_account_order: "manual")
    before = sidebar_key

    @user.update_manual_account_order("depository", [ accounts(:connected).id, accounts(:depository).id ])

    assert_not_equal before, sidebar_key
  end

  test "currency flag is the flag of the currency's country" do
    assert_equal "\u{1F1E8}\u{1F1E6}", currency_flag("CAD")
    assert_equal "\u{1F1FA}\u{1F1F8}", currency_flag("usd")
    assert_equal "\u{1F1EA}\u{1F1FA}", currency_flag("EUR")
  end

  test "no currency flag without a single country" do
    assert_nil currency_flag("XAU")
    assert_nil currency_flag("BTC")
    assert_nil currency_flag("NOPE")
    assert_nil currency_flag(nil)
  end

  test "an account without a logo shows its currency's flag, not its initial" do
    account = accounts(:depository)
    account.update!(currency: "CAD")
    html = render(partial: "accounts/logo", locals: { account: account })

    assert_includes html, currency_flag("CAD")
    assert_not_includes html, ">#{account.name.first}<"
  end

  private
    def sidebar_key
      account_sidebar_tabs_cache_key(family: @user.family, active_tab: "all", mobile: false)
    end
end
