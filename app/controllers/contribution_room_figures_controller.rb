class ContributionRoomFiguresController < ApplicationController
  before_action :set_figure, only: %i[update destroy]

  def create
    figure = Current.family.contribution_room_figures
      .find_or_initialize_by(user: Current.user, kind: figure_params[:kind], tax_year: figure_params[:tax_year])
    save(figure)
  end

  def update
    save(@figure)
  end

  def destroy
    @figure.destroy!
    redirect_to contribution_room_path(year: @figure.tax_year), notice: t(".deleted")
  end

  private
    def set_figure
      @figure = Current.family.contribution_room_figures.where(user: Current.user).find(params[:id])
    end

    def figure_params
      params.require(:contribution_room_figure).permit(:kind, :tax_year, *ContributionRoomFigure::AMOUNT_FIELDS)
    end

    def save(figure)
      if figure.update(figure_params)
        redirect_to contribution_room_path(year: figure.tax_year), notice: t("contribution_room_figures.saved")
      else
        redirect_to contribution_room_path(year: figure_params[:tax_year]), alert: figure.errors.full_messages.to_sentence
      end
    end
end
