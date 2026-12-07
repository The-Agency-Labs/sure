# One sector's share of a fund (see the create_security_sector_weights
# migration). InvestmentAllocation splits a fund holding across these.
class Security::SectorWeight < ApplicationRecord
  belongs_to :security

  validates :sector, presence: true, uniqueness: { scope: :security_id }
  validates :weight, numericality: { greater_than_or_equal_to: 0 }
end
