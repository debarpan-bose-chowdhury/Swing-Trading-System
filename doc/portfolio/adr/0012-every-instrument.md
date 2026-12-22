# 12. Every instrument is recorded

Date: 2026-12-22

## Status

Accepted (Deba, 22 Dec 2026, from the PR 37 review: "Implement 1 to 5", point 2, and "Build it this way").

## Context

The sync recorded NSE delivery fills only. A share bought on BSE, an intraday trade, a futures or options contract, a
currency or commodity contract never reached the record, so Angel One's holdings and the record could differ for reasons the
record could not explain, and the owner's own trading had no journal. The record should hold everything the account does.

## Decision

- **One ticker per instrument** (`portfolio/core/instruments.py`). A delivery share is its NSE symbol whichever exchange
  filled it: shares bought on BSE are the same shares in the demat, so they merge with the NSE stock. A stock listed only on
  BSE keeps its BSE symbol. An intraday trade is `INTRADAY:<symbol>`, so its lots never mix with delivery lots (it is taxed
  as speculative business income). A contract is `<exchange>:<tradingsymbol>`, e.g. `NFO:NIFTY30DEC2623000CE`.
- **Parts.** Only delivery shares can be the strategy's (the buy-list rule, ADR 0005). Intraday trades and contracts always
  go to the own part.
- **Shorts.** A contract or an intraday trade may go short: a sale beyond what is held opens a short position (quantity below
  0) and later buys close it, oldest sale first; each realised piece is marked short (the journal's `direction`). A delivery
  share never goes short: an oversold delivery sale stays an OVERSELL flag.
- **Intraday left open.** An intraday buy still held at the day's end was converted to delivery at Angel One: the sync moves
  it to the own part's delivery shares at the same cost (the intraday sale realises nothing; the delivery lot carries the
  charges). An intraday short left open is a digest line.
- **Expiry.** A contract whose expiry (from the reply's `expirydate`, else the date in its symbol) is on or before the sync's
  day is closed at Angel One's last price, 0 when it shows none (an option out of the money expires worthless), as an
  ESTIMATED sale or buy the owner corrects from the contract note (`corrections.csv`). A Buy or Sell price of 0 is allowed for
  a contract only.
- **Reconcile.** Open contracts are compared with Angel One's net positions; a gap is booked ESTIMATED at its last price.
  Delivery shares are compared with the holdings, NSE and BSE together, as before.
- **Prices.** What the store does not hold (a BSE-only stock, a contract) is valued at Angel One's last price from the newest
  holdings or positions reply (`priced` = `broker` in `holdings.csv`), else at cost. NAV is the strategy part's only, so this
  changes no NAV.
- **Charges.** NSE delivery stays the costsFile's model (the strategy's own sizing model, `app/config/analyst.json`). Every
  other segment comes from the portfolio config's `segmentCosts`, Angel One's published rates
  (angelone.in/exchange-transaction-charges, read 22 Dec 2026), which hold only what differs: the exchange charge by
  exchange, STT or CTT, stamp duty and IPFT, and whether brokerage is the percentage model or ₹20 an order. Brokerage,
  SEBI fees, GST and DP still come from the costs block, so no setting is in two places. Futures and options brokerage is
  counted an order (each distinct order id in a ticker's day and side).

## Consequences

- The journal shows the owner's intraday and derivative P&L next to the delivery trades; holdings.csv shows short positions
  with a value below 0.
- Commodity and currency quantities are taken as units, as for NFO; Angel One may report MCX quantities in lots. If a
  contract note shows lots, the P&L of those rows is off by the lot size until the reader learns the multiplier (unverified
  until such a trade happens).
- BSE delivery and intraday use the A and B group exchange rate; other BSE groups (and BSE stock options) differ slightly.
- An exchange this reader does not know makes the sync partial with a line naming it; its trades are not recorded.
