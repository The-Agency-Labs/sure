class AddCountsAsIncomeToCategories < ActiveRecord::Migration[8.1]
  # Which categories hold income. Money coming in under any other category is
  # a refund of spending in that category, not income.
  #
  # The backfill marks each family's default "Income" category, matched by
  # name case-insensitively against the names this migration lists, so it
  # gives the same result whenever it runs.
  INCOME_NAMES = [ "income", "bevétel", "einkommen", "entrate", "gelir", "ingresos", "ingressos", "przychody", "rendimento", "revenu", "thu nhập", "дохід", "доход", "收入" ].freeze

  def up
    add_column :categories, :counts_as_income, :boolean, default: false, null: false

    execute <<~SQL.squish
      UPDATE categories SET counts_as_income = true
      WHERE parent_id IS NULL AND LOWER(name) IN (#{INCOME_NAMES.map { |n| connection.quote(n) }.join(", ")})
    SQL
  end

  def down
    remove_column :categories, :counts_as_income
  end
end
