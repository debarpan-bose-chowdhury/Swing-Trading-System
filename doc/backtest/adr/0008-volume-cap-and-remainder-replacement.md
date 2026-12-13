# 8. Volume cap with spill-over, and remainder replacement

Date: 2026-12-12

## Status

Accepted (Deba asked for a volume cap, design §2 and §8; remainders, design §16.7). Off by default.

## Context

With the cap off, an order of any size fills in full at the open, however thin the name. zipline's `VolumeShareSlippage`
caps a fill at a share of the bar's volume; the live config has the same idea as `liquidity.maxParticipationPct`. A capped
order leaves a remainder. The live rules re-issue a STOP every session while a position is open, so a naive queue would add a
new full-size STOP to every unfilled remainder.

## Decision

- `execution.volumeCapPct` is null (off) or `{bucket: percent}`: a fill uses at most that percent of the session's volume
  (a bucket that is not listed is not capped). A session with no known volume fills nothing.
- What the cap (or a circuit lock) held back is a remainder: it waits for the next session's open, keeps its parent's
  submission date and so expires with it after `fill.carryOverDays` calendar days.
- A new order for the same ticker and side replaces a pending remainder: the latest intent wins.
- A sell remainder is dropped once nothing is held, so it can never sell a later position.
- A ticker and side fills at most once per session. Each capped session raises `VOLUME_CAP:<ticker>`.
- A buy shortfall from cash is not a remainder (it is `SHADOW_SHORTFALL`, as today).

## Consequences

- A STOP re-issued every day while the cap spills the sale never sells more than is held and never doubles the remainder (a
  broker test holds this).
- A re-issued order that is not yet due replaces a remainder that was due, so for one session nothing of that ticker and side
  sells. Accepted as a small delay.
- Unrelated to the cap and unchanged from the old engine: a plain SELL that found nothing to sell stays queued until it
  expires, so a re-buy of the same name inside that window can be sold by it.
- The cap is per bucket in percent; the live `liquidity.maxParticipationPct` is a fraction (0.01 = 1%).
