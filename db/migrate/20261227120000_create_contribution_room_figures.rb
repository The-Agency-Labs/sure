class CreateContributionRoomFigures < ActiveRecord::Migration[8.1]
  # Figures a person enters from CRA for one registered-account kind and tax
  # year: the room on January 1 (TFSA and FHSA participation room, the RRSP
  # deduction limit), FHSA contributions made before that year, and the RRSP
  # inputs for next year's room (earned income, pension adjustment). Any of
  # them may be blank; ContributionRoom estimates what is not given.
  def change
    create_table :contribution_room_figures, id: :uuid do |t|
      t.references :family, null: false, foreign_key: true, type: :uuid
      t.references :user, null: false, foreign_key: true, type: :uuid
      t.string :kind, null: false
      t.integer :tax_year, null: false
      t.decimal :room, precision: 19, scale: 4
      t.decimal :lifetime_contributed, precision: 19, scale: 4
      t.decimal :earned_income, precision: 19, scale: 4
      t.decimal :pension_adjustment, precision: 19, scale: 4

      t.timestamps
    end

    add_index :contribution_room_figures, [ :user_id, :kind, :tax_year ], unique: true,
      name: "index_contribution_room_figures_on_user_kind_year"
    add_check_constraint :contribution_room_figures, "kind IN ('tfsa', 'rrsp', 'fhsa')",
      name: "chk_contribution_room_figures_kind"
  end
end
