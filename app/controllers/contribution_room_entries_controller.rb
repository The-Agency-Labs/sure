# Sets how one transaction on a registered account counts towards contribution
# room. Room is per person, so only the account owner can change it.
class ContributionRoomEntriesController < ApplicationController
  def update
    entry = Current.family.entries.joins(:account)
      .where(accounts: { owner_id: Current.user.id }, entryable_type: "Transaction")
      .find(params[:id])
    transaction = entry.entryable
    choice = params[:count].presence_in(ContributionRoom::OVERRIDES)

    extra = (transaction.extra.is_a?(Hash) ? transaction.extra : {}).except(ContributionRoom::OVERRIDE_KEY)
    extra[ContributionRoom::OVERRIDE_KEY] = choice if choice
    transaction.update!(extra: extra)

    redirect_to contribution_room_path(year: params[:year]), notice: t(".updated")
  end
end
