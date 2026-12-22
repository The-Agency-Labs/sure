# Run inside Sure's web container by proxy-prices.sh:
#   bin/rails runner /dev/stdin SYMBOL MIC FROM_DATE
# Has Sure resolve the security with its own provider, import its daily
# prices, and print them as one JSON line for the ingest loader (stand-in
# "proxy" securities, see ingest/src/ingest/loader.py). Sure stays the only
# thing that talks to the price provider.
sym, mic, from = ARGV[0], ARGV[1], Date.iso8601(ARGV[2])
sec = Security::Resolver.new(sym, exchange_operating_mic: mic).resolve
abort "PRICES_ERROR could not resolve #{sym}|#{mic}" if sec.nil?
abort "PRICES_ERROR #{sym}|#{mic} resolved offline (provider unavailable?); not using it" if sec.offline?
sec.import_provider_prices(start_date: from, end_date: Date.current)
rows = sec.prices.where(date: from..Date.current).order(:date).pluck(:date, :price, :currency)
abort "PRICES_ERROR no prices for #{sym}|#{mic} since #{from}" if rows.empty?
puts "PRICES_JSON " + { ticker: "#{sym}|#{mic}", currency: rows.last[2], closes: rows.to_h { |d, p, _| [ d.iso8601, p.to_s ] } }.to_json
