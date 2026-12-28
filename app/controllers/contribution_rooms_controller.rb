class ContributionRoomsController < ApplicationController
  def show
    @room = ContributionRoom.new(Current.family, Current.user)
    @years = (@room.kinds_held.flat_map { |kind| @room.years(kind).map(&:year) } + [ Date.current.year ]).uniq.sort
    @year = params[:year].to_i.presence_in(@years) || Date.current.year

    @breadcrumbs = [ [ t("breadcrumbs.home"), root_path ], [ t(".title"), nil ] ]
  end
end
