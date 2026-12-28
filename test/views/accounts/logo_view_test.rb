require "test_helper"

class AccountsLogoViewTest < ActionView::TestCase
  setup do
    @account = accounts(:depository)
  end

  test "a logo sits over the initials and removes itself when it fails to load" do
    render partial: "accounts/logo", locals: { account: @account, url: "https://example.com/logo.png" }

    assert_select "span.relative" do
      assert_select "div", text: "\u{1F1FA}\u{1F1F8}" # USD account: its currency's flag
      assert_select "img[src='https://example.com/logo.png'][data-controller='image-fallback'][data-action='error->image-fallback#remove']" \
        "[data-image-fallback-retry-value='true'][data-image-fallback-release-permanent-value='true']"
      assert_select "img[onerror]", count: 0
    end
  end

  test "an account without a logo shows only its currency's flag" do
    render partial: "accounts/logo", locals: { account: @account, url: nil }

    assert_select "img", count: 0
    assert_select "div", text: "\u{1F1FA}\u{1F1F8}"
  end

  test "an account whose currency has no country shows only the initials" do
    @account.currency = "XAU"
    render partial: "accounts/logo", locals: { account: @account, url: nil }

    assert_select "img", count: 0
    assert_select "div", text: @account.name.first
  end
end
