class AllocationsController < ApplicationController
  def show
    @accounts = Current.family.investment_statement(user: Current.user).investment_accounts.alphabetically.to_a
    @account = @accounts.find { |account| account.id == params[:account_id] }
    @grouping = params[:by].presence_in(InvestmentAllocation::GROUPINGS) || "sector"
    @allocation = InvestmentAllocation.new(Current.family, accounts: @account ? [ @account ] : @accounts)
    @slices = @allocation.slices(@grouping)

    @breadcrumbs = [ [ t("breadcrumbs.home"), root_path ], [ t(".title"), nil ] ]
  end
end
