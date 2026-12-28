# Fork changes

This fork (The-Agency-Labs/sure) runs its own images, built from `main` by
`.github/workflows/build.yml` and published as `ghcr.io/the-agency-labs/sure`.
Upstream (we-promise/sure) changes are merged in; upstream's images are not
used.

Base: upstream release `v2026.12.9`. Each entry below is a change carried on
top of it.

## Canadian DCPP account subtype

- **What:** Investment accounts can be a Canadian Defined Contribution Pension
  Plan (DCPP), as their own subtype next to upstream's generic pension.
- **Why:** Upstream had only a generic pension subtype for this account.
- **Files:** `app/models/investment.rb`
- **Date:** 2026-12-06

## Total return and gain over tax cost

- **What:** Investment accounts show total return, and a second figure,
  "Return excl. discount", measured from the market price on the purchase date
  rather than the price paid. A trade can carry an optional `market_price`
  (stored in the trade's `extra` JSON, accepted by the trades API).
- **Why:** The account chart shows the balance's change, so money paid in
  reads as growth. And an employee share purchase plan buys at a discount that
  is taxed as income, so the market price on the trade date is the tax cost.
  The second figure replays buys at that price (price paid where none is
  recorded).
- **Ported onto upstream's lot book:** upstream replaced the cost-basis tracker
  with `Holding::LotBook`. The replay now uses it, with the account's cost
  basis method (average or FIFO), like the stored cost basis.
- **Files:** `app/models/account/total_return.rb`, `app/models/holding.rb`,
  `app/models/trade.rb`, `app/components/UI/account/chart.{rb,html.erb}`,
  `app/views/holdings/show.html.erb`, `app/controllers/api/v1/trades_controller.rb`,
  `app/views/api/v1/trades/_trade.json.jbuilder`, `spec/requests/api/v1/trades_spec.rb`,
  `spec/swagger_helper.rb`, `docs/api/openapi.yaml`, `config/brakeman.ignore`,
  locales, tests.
- **Date:** 2026-12-07

## Prices refresh every 15 minutes in market hours

- **What:** A scheduled job refreshes the prices of held securities every 15
  minutes while markets are open.
- **Why:** Sure stored one price per day and imported market data once a
  day, so investment balances moved only overnight. Runs 09:30-16:15 New York
  time on weekdays; refreshing an investment account also refreshes its prices
  straight away.
- **Files:** `app/jobs/live_prices_job.rb`, `app/models/live_prices.rb`,
  `config/schedule.yml`, `app/controllers/accounts_controller.rb`, tests.
- **Date:** 2026-12-07

## Fewer repeated price requests

- **What:** The price importer does not refetch the same security's prices
  again within a short window, and refetches carried-forward prices only for
  recent days.
- **Why:** Weekend and holiday gap-filled prices stay provisional for 7 days
  and the provider never supplies them, so every sync fetched each held
  security again. After one fetch, others skip that refetch for 10 minutes;
  clearing the cache still fetches.
- **Files:** `app/models/security/price/importer.rb`, its test.
- **Upstream now does part of this:** the original change also spaced out
  Yahoo requests. Upstream `v2026.12.9` has its own request throttle in
  `app/models/provider/yahoo_finance.rb`, so that part was dropped in favour of
  upstream's. Only the importer's burst guard remains.
- **Date:** 2026-12-07

## Currency flag on accounts without a logo

- **What:** An account with no logo shows its currency's flag instead of the
  first letter of its name.
- **Why:** Most accounts share an institution's initial, so the letter said
  little. X-codes and crypto, which have no single country, keep the letter.
  Upstream's `test/views/accounts/logo_view_test.rb` was changed to expect the
  flag.
- **Files:** `app/helpers/accounts_helper.rb`, `app/views/accounts/_logo.html.erb`,
  `test/helpers/accounts_helper_test.rb`
- **Date:** 2026-12-07

## Allocation page with sector look-through for funds

- **What:** An allocation page (`/allocation`) that splits each fund across the
  sectors it holds, from stored per-fund sector weights
  (`security_sector_weights` table).
- **Why:** Grouping a fund under one sector hides what it holds.
- **Overlap with upstream:** upstream `v2026.12.9` added an allocation
  breakdown in `InvestmentStatement`, including by sector, but by each
  security's own sector, with no look-through. The fork's page is kept as is.
- **Files:** `app/controllers/allocations_controller.rb`,
  `app/models/investment_allocation.rb`, `app/models/security.rb`,
  `app/models/security/sector_weight.rb`, `app/views/allocations/show.html.erb`,
  `app/views/layouts/application.html.erb`, `config/routes.rb`, locales,
  `db/migrate/20261207120000_create_security_sector_weights.rb`, tests.
- **Date:** 2026-12-07

## Inflows under spending categories count as refunds

- **What:** A category can be marked as counting as income (the default
  Income category is, by backfill). Money coming in is income only under such
  a category, or uncategorized and not on a credit card. Any other inflow is a
  refund that reduces its category's spending.
- **Differs from upstream, on purpose:** a category's monthly average counts a
  refund month as (negative) spending, and a category created without the
  income mark files inflows as refunds. Two upstream tests were changed to
  match (`test/models/income_statement_test.rb`,
  `test/controllers/reports_controller_test.rb`).
- **Why:** Sure counted every inflow as income, so a card refund filed under
  Shopping raised income and left Shopping's spending unchanged.
- **Files:** `app/models/category.rb`, `app/models/transaction.rb`,
  `app/models/income_statement/{scoped_transactions_query,daily_expense_totals,totals}.rb`,
  `app/controllers/reports_controller.rb`, `app/controllers/categories_controller.rb`,
  `app/views/categories/_form.html.erb`, locales,
  `db/migrate/20261207130000_add_counts_as_income_to_categories.rb`, tests.
- **Date:** 2026-12-07

## Contribution room for TFSA, RRSP and FHSA

- **What:** A Contribution room page (`/contribution_room`) showing, per
  person and year, the room on January 1, what went in and out, the room left
  and next year's projected room. DCPP contributions are shown as the coming
  pension adjustment. You enter CRA's figures once (room, plus FHSA earlier
  contributions and, optionally, RRSP earned income and pension adjustment);
  each year after is rolled forward from your accounts' transactions. A later
  figure replaces the rolled-forward one. Each transaction can be marked as
  not counted, counted, or (RRSP, first 60 days) counted for the year before.
- **Why:** To see contributions towards each registered account type and the
  room left, without working it out by hand.
- **Rules:** TFSA withdrawals come back the next January; FHSA carries up to
  $8,000 of unused room, $40,000 lifetime; RRSP adds 18% of earned income up
  to the yearly limit, less the pension adjustment. Direct transfers between
  your own accounts of one kind, dividends/interest and fees are not counted.
  Yearly limits live in `config/contribution_limits.yml`; a missing year stops
  the roll-forward until it is added.
- **Files:** `app/models/contribution_room.rb`, `app/models/contribution_room_figure.rb`,
  `app/controllers/contribution_room{s,_figures,_entries}_controller.rb`,
  `app/views/contribution_rooms/`, `config/contribution_limits.yml`,
  `config/routes.rb`, `app/views/layouts/application.html.erb`, locales,
  `db/migrate/20261227120000_create_contribution_room_figures.rb`, tests.
- **Date:** 2026-12-27

## Own image build; upstream release workflows removed

- **What:** `.github/workflows/build.yml` builds the image for linux/amd64 on
  every pull request and publishes `:latest` and `:<commit sha>` on every push
  to `main`, using `GITHUB_TOKEN`. Upstream's test workflow (`ci.yml`, called
  from `pr.yml`, read-only, no secrets) is kept. Upstream's other workflows
  (image publish, Helm chart, mobile, desktop, LLM evals and pricing, docs,
  pipelock, Maybe mirror) and the tests that read them (`test/workflows/`) are
  removed.
- **Why:** The fork runs its own images and has no use for upstream's release
  machinery or its secrets.
- **Files:** `.github/workflows/`, `test/workflows/` (removed)
- **Date:** 2026-12-27

## Not in this fork's `main`

- The `ingest/` bank import pipeline (on the `ingest-pipeline` branch) is not
  merged here.
