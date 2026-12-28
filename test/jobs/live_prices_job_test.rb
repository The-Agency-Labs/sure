require "test_helper"

class LivePricesJobTest < ActiveJob::TestCase
  test "on its schedule it does nothing outside market hours" do
    LivePrices.stubs(:market_open?).returns(false)
    LivePrices.any_instance.expects(:refresh).never
    LivePricesJob.perform_now
  end

  test "in market hours it refreshes accounts that hold securities" do
    LivePrices.stubs(:market_open?).returns(true)
    LivePrices.expects(:new).with { |accounts| accounts.any? && accounts.all? { |a| a.holdings.exists? } }.returns(stub(refresh: true))
    LivePricesJob.perform_now
  end

  test "given accounts it runs whatever the time" do
    LivePrices.stubs(:market_open?).returns(false)
    account = accounts(:investment)
    LivePrices.expects(:new).with([ account ]).returns(stub(refresh: true))
    LivePricesJob.perform_now([ account.id ])
  end
end
