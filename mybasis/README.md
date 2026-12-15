# mybasis: per-wallet crypto cost basis (US, 2025 and later)

Everything here runs on your own computer. Your exports, config and results live
in `private/`, which git ignores, so none of it can reach GitHub. No API keys are
needed.

## Why not just RP2?

From Jan 1, 2025 the IRS requires basis to be tracked **wallet by wallet**
(Rev. Proc. 2024-28; Treas. Reg. 1.1012-1(j)). RP2 still pools each coin across
all wallets, and its own README says not to use it for 2025+ US reporting until
its per-wallet work ([issue #135](https://github.com/eprbell/rp2/issues/135)) is
finished. `tools/perwallet.py` fills that gap: one lot queue per wallet and coin,
lots travel with the coins when you move them between your own wallets.

DaLI and RP2 stay useful as a cross-check of totals (step 5).

## Quickstart

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ../rp2 -e .          # your two forks, side by side
mkdir -p private/raw private/manual private/output
```

1. **Export your history** (all years, not just 2026), into `private/raw/`:
   - Coinbase: Profile > Reports > Generate report > Transaction history, CSV.
   - Ledger Live: each account > ... > Export operations history, CSV.
   - Anything else (another exchange, a friend's transfer): fill
     `private/manual/other_in.csv` / `_out.csv` / `_intra.csv` by hand
     (columns below).
2. **Convert** them to DaLI's manual format:
   ```bash
   python -I mybasis/tools/coinbase_to_manual.py private/raw/coinbase.csv --holder Vincent --prefix coinbase
   python -I mybasis/tools/ledger_to_manual.py private/raw/ledgerlive-operations.csv --holder Vincent --prefix ledger
   ```
   Rows the converters can't read go to `private/manual/*_REVIEW.txt`.
3. **Record your method** before any sale you plan to make: copy
   `config/standing_order.md.example` to `private/standing_order.md`, fill in
   the date and time, keep it.
4. **Run the per-wallet engine:**
   ```bash
   python -I mybasis/tools/perwallet.py --method hifo --method-from 2026-12-14T22:50:00-06:00 --year 2026 --fetch-prices
   ```
   Put the date and time you recorded your standing order in `--method-from`.
   Sales before it use FIFO, since a method only counts from when it's written down.
   `--fetch-prices` reads today's spot prices from Coinbase's public price API
   (no key). Leave it off and use `--price BTC=95000` or `--prices private/prices.csv`
   if you prefer. Outputs in `private/output/`:
   - `realized_2026.csv`: every lot slice sold, gain, short or long term
   - `income_2026.csv`: rewards and staking at fair value (ordinary income)
   - `open_lots.csv`: what you hold, per wallet, with basis
   - `harvest.csv`: lots under water at today's price, in the order your method
     would sell them; `best_qty_to_sell` / `best_loss` show the most loss you can
     book per wallet and coin
   - `REVIEW.txt`: sends with no matching receive, sells with too few lots, etc.
     Fix these first; each one usually means a missing export.
5. **Optional cross-check with RP2** (universal view, not for filing):
   ```bash
   cp mybasis/config/my_dali.ini.example private/my.ini
   dali_us -s -o private/output -p my_ private/my.ini
   rp2_us -m fifo -o private/output -p my_ private/output/my_crypto_data.ini private/output/my_crypto_data.ods
   ```

### Already have Koinly?

If Koinly has your 2022-2025 history right, export its per-wallet holdings at
Dec 31, 2025 as `wallet,asset,acquired,quantity,cost_usd` and run
`perwallet.py --opening-lots private/opening_2025.csv --start 2026-01-01`.
That skips re-deriving old years and starts 2026 from Koinly's lots.

## Choosing a method

| Method | Sells first | Typical effect |
|---|---|---|
| FIFO | oldest units | default if you record nothing; older units often have low basis, so larger gains, more of them long-term |
| LIFO | newest units | in between; mostly short-term |
| HIFO | highest-cost units | smallest gains or largest losses now; leaves low-basis units for later |

**Recommendation: HIFO, recorded as a standing order before you sell.** It
gives the lowest current-year tax and the cleanest loss harvest. The cost is
that later sales draw on lower-basis units, so you defer tax rather than avoid
it, and short-term gains can come up more often. FIFO is the safe choice if you
can't show when you recorded a method.

Rules behind that (check effective dates with your preparer):
- Specific identification for units at a broker can be made in your own books,
  including as a standing order, no later than the time of sale, through
  Dec 31, 2026: [Notice 2025-7](https://www.irs.gov/pub/irs-drop/n-25-07.pdf),
  extended by [Notice 2026-20](https://www.irs.gov/pub/irs-drop/n-26-20.pdf)
  ([summary](https://www.journalofaccountancy.com/news/2026/mar/adequate-identification-relief-extended-through-2026/)).
- Without a recorded identification, sales are FIFO within each wallet.
- Per-wallet tracking and the Jan 1, 2025 basis allocation:
  [Rev. Proc. 2024-28](https://www.irs.gov/pub/irs-drop/rp-24-28.pdf).
- Wash-sale rules do not apply to crypto under current law. H.R. 10357 would
  change that; it passed Ways and Means on Sep 16, 2026 and was not law as of
  the latest sources found
  ([EY](https://taxnews.ey.com/news/2026-1972-ways-and-means-approves-digital-assets-tax-bill)).
  Check before relying on a sell-and-rebuy harvest.

## Choices the engine makes (change them if your preparer disagrees)

- Network fee on a move between your own wallets: treated as a small sale of
  the fee units at fair value (`--transfer-fee dispose`, default). Use
  `--transfer-fee carry` to roll their basis into the coins that arrived.
- Coinbase "Convert" = sale of the first coin plus purchase of the second at the
  same dollar value.
- Rewards and staking: income at fair value when received, and that value is the
  basis.
- Which units move on a transfer follows the same method (HIFO moves the
  highest-cost units). Record that in your standing order if you use it.
- Transfers are paired when the receive is within 1 hour before to 72 hours
  after the send, at a different wallet, for up to 2% less.

## Manual CSV columns

- `*_in.csv`: Unique ID, Timestamp, Asset, Exchange, Holder, Transaction Type
  (BUY, INCOME, STAKING, INTEREST, AIRDROP, GIFT...), Spot Price, Crypto In,
  Crypto Fee, USD In No Fee, USD In With Fee, USD Fee, Notes
- `*_out.csv`: Unique ID, Timestamp, Asset, Exchange, Holder, Transaction Type
  (SELL, FEE, GIFT, DONATE), Spot Price, Crypto Out No Fee, Crypto Fee, Crypto
  Out With Fee, USD Out No Fee, USD Fee, Notes
- `*_intra.csv`: Unique ID, Timestamp, Asset, From Exchange, From Holder, To
  Exchange, To Holder, Spot Price, Crypto Sent, Crypto Received, Notes

Timestamps need a time zone, e.g. `2026-03-01 14:00:00+00:00`.

## Tests

```bash
python -I -m unittest discover -s mybasis/tests
```

This is a working tool, not tax advice. Have a preparer review the output
before you file.
