class CreateSecuritySectorWeights < ActiveRecord::Migration[8.1]
  # A fund's split across sectors, as a percentage of the fund, so a holding of
  # the fund can be looked through by sector. Not normalised on the way in: a
  # fund's sectors can sum to less than 100 (cash, bonds), and the reader
  # divides by the sum.
  def change
    create_table :security_sector_weights, id: :uuid do |t|
      t.references :security, null: false, foreign_key: true, type: :uuid
      t.string :sector, null: false
      t.decimal :weight, precision: 9, scale: 6, null: false
      t.string :source
      t.date :as_of

      t.timestamps
    end

    add_index :security_sector_weights, [ :security_id, :sector ], unique: true
    add_check_constraint :security_sector_weights, "weight >= 0 AND weight <> 'NaN'",
      name: "chk_security_sector_weights_weight_nonnegative"
  end
end
