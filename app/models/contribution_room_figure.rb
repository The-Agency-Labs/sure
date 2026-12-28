# What a person copied from CRA for one kind of registered account and one tax
# year. See ContributionRoom for how the figures are rolled forward.
class ContributionRoomFigure < ApplicationRecord
  belongs_to :family
  belongs_to :user

  FIELDS_BY_KIND = {
    "tfsa" => %i[room],
    "fhsa" => %i[room lifetime_contributed],
    "rrsp" => %i[room earned_income pension_adjustment]
  }.freeze
  AMOUNT_FIELDS = FIELDS_BY_KIND.values.flatten.uniq.freeze

  before_validation :clear_fields_the_kind_does_not_use

  validates :kind, inclusion: { in: ContributionRoom::KINDS }
  validates :tax_year, numericality: { only_integer: true, greater_than_or_equal_to: ContributionRoom::FIRST_YEAR }
  validates :tax_year, uniqueness: { scope: %i[user_id kind] }
  # Room can be below zero: that is an over-contribution CRA reports too.
  validates :room, numericality: true, allow_nil: true
  validates :lifetime_contributed, :earned_income, :pension_adjustment,
    numericality: { greater_than_or_equal_to: 0 }, allow_nil: true
  validate :some_figure_given
  validate :user_in_family

  scope :chronological, -> { order(:tax_year) }

  private
    def clear_fields_the_kind_does_not_use
      used = FIELDS_BY_KIND.fetch(kind, [])
      (AMOUNT_FIELDS - used).each { |field| self[field] = nil }
    end

    def some_figure_given
      return if FIELDS_BY_KIND.fetch(kind, []).any? { |field| self[field].present? }

      errors.add(:base, :blank_figures)
    end

    def user_in_family
      return if user.nil? || family.nil? || user.family_id == family_id

      errors.add(:user, :invalid)
    end
end
