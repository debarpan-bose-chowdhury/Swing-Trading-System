# Market data module: user guide

For Deba. How to fill the market data store on Beast, keep it current, check it, measure the sources and change them. The
design is in [architecture.md](architecture.md); the reasons are in [adr/](adr/).

Every command runs from the repo root (the folder with `CLAUDE.md`), in `cmd` on Beast or a terminal elsewhere:

```
uv run --project marketdata python -m marketdata <command>
```

Below, `md <command>` is short for that line.

## 1. What it does

One store holds every price, index, corporate action, instrument, market cap, holiday, surveillance list and the Nifty 50
TRI. `md update` brings it up to the newest final session (NSE marks a session final at 20:00 IST). The live stages, the
backtest and HPO read it; none of them fetches market data any more.

## 2. Install

Once on each PC, and again after a pull that changes `marketdata/pyproject.toml` or `marketdata/uv.lock`:

```
uv sync --project marketdata
uv run --project marketdata python -m marketdata --help
```

## 3. Where the store lives: MARKETDATA_HOME

The store is one file, `marketdata.duckdb`, in a folder of its own, with `logs\`, `verify\` and `cache\` beside it.

- Put it **outside OneDrive** and **outside the repo**. OneDrive syncing a database file while it is written can corrupt it,
  and the store refuses a folder inside the repo.
- Set the folder in `MARKETDATA_HOME`. Without it, config `paths.home` is used, else `C:\MarketData` on Windows and
  `~/.marketdata` elsewhere.
- Prefer `MARKETDATA_HOME` to `paths.home`: when the config itself fails to load, the run log goes to `MARKETDATA_HOME` or the
  default folder, never to `paths.home`.

On Beast, set it once as a Windows user environment variable, then open a new `cmd`:

```
setx MARKETDATA_HOME C:\MarketData
```

## 4. Credentials

SmartAPI needs four values: `ANGEL_API_KEY`, `ANGEL_CLIENT_CODE`, `ANGEL_MPIN`, `ANGEL_TOTP_SECRET`. The run mail needs
`SMTP_USER` and `SMTP_PASSWORD`. Give them in one of two ways:

1. **Windows user environment variables** (System Properties → Environment Variables → User variables, or `setx NAME value`).
2. **The credentials file.** Copy `marketdata\credentials.env.example` to `marketdata\credentials.env` and fill it in. That
   file is git-ignored; never commit it or paste its values anywhere. OneDrive syncs the repo folder, so if the repo is in
   OneDrive, keep the file elsewhere and set `MARKETDATA_CREDENTIALS` to its full path.

A variable set in the environment wins over the file. A value still in `<angle brackets>` counts as not set. With any of the
four `ANGEL_*` values not set, SmartAPI is left out of the run and the other sources still run.

The module reads no `.env` file: only the environment and this credentials file. `md status` says whether the SmartAPI
values are set, never what they are. Secrets are never logged or stored, and `verify` scrubs any secret of 8 or more
characters from what it writes; a shorter value (the 4-digit MPIN) is left as it is.

For the scheduled task, check once on Beast that the run log (section 9) has no line "smartapi left out of this run". If it
has, the task doesn't see your user variables: use the credentials file.

## 5. First fill on Beast

```
md backfill
```

- **A store from before the preference-bonus fix must be filled fresh.** If the store's corporate actions were fetched before
  the fix that stops reading a bonus of preference shares ("Bonus Ncrps 4:1") as an equity bonus, delete
  `<MARKETDATA_HOME>\marketdata.duckdb` and run the backfill again: fetching again does not remove such a wrong bonus
  (architecture.md, Known shortcuts and risks). A store that never ran `update` or `backfill` needs nothing.

- It fills every session from `historyStart` (2007-09-17) to the newest final session. `--from YYYY-MM-DD` and
  `--to YYYY-MM-DD` narrow it.
- It reads the backtest's old bhavcopy cache (`backtest\data\bhav\raw`, config `nseFiles.localDirs`) before the network, so
  it downloads only the days that are missing there.
- It is resumable. If it stops (Ctrl-C, sleep, power cut), run the same command again: it goes on from where it stopped.
- Until a backfill has covered 2007-09-17, `md update` and `md check` report "behind" (exit 3) with "run backfill".
- Run it from 2007-09-17 in one go. The day files before about 2011 carry no ISIN, so renames from those years come from
  NSE's symbol-change file, which the backfill downloads first (step `symbolChanges`). If the download fails it reads the copy
  the old backtest saved (`backtest\data\bhav\samples\symbolchange.csv`, config `nseFiles.symbolChangeCopy`) and says so.
- Before you rely on the renames, look at the file once: open `<MARKETDATA_HOME>\cache\nse_files\symbolchange.csv` and check
  that each line ends in old symbol, new symbol, date like `15-JUN-2004`, and that two or three dates are the first day the
  new symbol shows in the day files (`backtest\data\bhav\raw\<day>.csv`). The update fetches the file again once a week.
- Then count the file's rows dated 2007-09-17 to 2011 whose new symbol trades in the bhavcopy cache on a day before the row's
  date: another company held that symbol before the rename. The store refuses each such link (an `issues` row of kind
  `link_conflict`), so that stock's history still restarts at the rename. If there are many, tell Claude.
- For a rename the file lacks, write a CSV with the columns `old,new,date` (date as `YYYY-MM-DD`, the first day of the new
  symbol; other columns such as a note are ignored) and set `symbolMap` to its path in your overlay (section 11). The next
  update or backfill links it. A wrong row fails the step, naming its line, and the step stores nothing in that run.
  `backtest\config\symbol_map.csv` (the old backtest's table) has no date column and is not read.

- The holiday list NSE serves starts in 2011. For the years before, the backfill treats a weekday with no bar in any day file
  or index file (while the next session has bars) as a holiday and stores it (step `inferredHolidays`, a "holidays: ...
  inferred" note). A year from 2011 on is never filled this way, nor one that has a calendar day from a source (the special
  sessions the backfill adds itself don't count): a failed
  download of its list is retried instead.
- An ETF keeps its symbol when the fund house changes its ISIN (a scheme merger), so a new ISIN of the same fund house under
  that symbol continues the same series. Another fund house's units under the symbol start a new series, with an issue
  `fund_house_changed`. A company's other security under one symbol is still refused (`instrument_refused`). A day whose bar
  was left out that way is asked again, once, by the next backfill.
- A session stored without its ETFs (the newest session of every run before the fix of 26 Dec 2026, as NSE's listing file names
  none) is asked again by the next backfill. So are index days a source lacked: each is asked of the next source in the order.
- Yahoo answers "possibly delisted" for every stock that has left the market, and now and then for one that still trades. Such a
  stock is asked once more in the same run; if it still gets no answer, a note and a `source_empty` issue name it, and the next
  backfill asks for it again.

Then the TRI. The backfill fetches its history from niftyindices.com, and each update then adds the new sessions. The site
has two addresses for it: the one that answers is asked first from then on, and the log has a warning for each that failed,
with what it answered. If both fail, download the Nifty 50 TRI history as CSV from niftyindices.com by hand and import it:

```
md import-tri <path to the CSV>
```

The CSV needs a `Date` column and a `Total Returns Index` or `Close` column. A file with an unreadable date, a missing or
non-positive close, or two different closes on one date (an exact repeated row is dropped) is refused and nothing is stored. So is
one that is not the index's total return: a price index file (`Open`, `High`, `Low` and `Close`, or the price index's own values),
an `Index Name` other than the one asked for (`--name`, default `NIFTY 50`), a date after today, a value out of line with the price
index of that day, a jump of over 35% between neighbouring days (the store's included), or a change between neighbouring days that is
not the price index's plus dividends (more than 0.02% below it or 0.5% above): a wrong, rounded or misdated value, or another index's.
A file with no stored value within 12 days of it whose values are all off by one factor can't be told: compare its first value with
the site's.
A backtest run refuses a TRI with a gap of more than 5 sessions inside its span.

Check the result:

```
md status
```

## 6. Keep it current: the scheduled task

```
md schedule --install
```

This creates the Windows Task Scheduler task "MarketData Update". It runs `update --scheduled`:

- daily at 20:30 IST, then every 30 minutes for 3 hours;
- at start-up (after 5 minutes) and at log-on (after 2 minutes);
- as soon as it can after a start missed while the PC was off or asleep, waking the PC if it sleeps;
- whether or not you are logged on, never two at once, and again every 30 minutes up to 6 times after a failure.

Each run fills every session since the newest one stored, so a missed day or a week offline is caught up by the next run.
Once a run has ended without an error, the later repeats of that evening do nothing; after a failed or incomplete run they
try again. `update` without `--scheduled` always runs.

- `--at HH:MM` sets another daily time (IST).
- `md schedule --show` prints the task as Windows has it; `md schedule --remove` deletes it.
- The task runs the marketdata environment's own Python, `marketdata\.venv\Scripts\python.exe -m marketdata update
  --scheduled`, never `uv run`. Run `uv sync --project marketdata` once before installing, and again after `marketdata/uv.lock`
  changes: the task never syncs. If Windows says access is denied, run it again from an administrator prompt.
- The task runs in the repo folder. If the repo is in OneDrive, mark the folder "Always keep on this device".

## 7. Check it

```
md check          one line and an exit code: is the store fresh and was the last run ok?
md status         what is stored, why it is behind, the last run, gaps, the sources and their order
md status --json  the same, for a program
```

`check` exits 0 when the newest final session is stored and the last run was ok or partial, 3 when the store is behind or
the history needs a backfill (each line names the command that fixes it), and 1 when the last run failed or an
entry you stored with `add-action` can't be right (section 8a's rules: `Wrong entry`).

`status` also lists the sources skipped after a refused SmartAPI login. Fix the credentials, then let the next run try again:

```
md clear-refusal smartapi
```

`check` and `status` only read the store. They write no log and create no folder. `clear-refusal` (and `import-tri`, section
5) log to their own file (section 9) when the home holds a store; on a home without one they create nothing.

## 8. Measure the sources: verify

The orders for prices, indices and corporate actions were chosen from this test (`"chosen": true`); the others are still
placeholders (`"chosen": false`). Run it again to check a choice:

```
md verify
```

It asks every source, through the same code the update uses, for the same stocks and sessions, and writes
`<home>\verify\<date-time>\summary.md` with the numbers and a suggested order per data set. It never changes config.

- `--sources nse_files,yahoo` measures only those; `--years N` sets the window (default 2); `--limit N` takes only the first
  N stocks; `--stress` also steps each source's call rate up to its declared limit, never above it.
- In the corporate-actions table, a source's `splits` counts stock-days with a split or bonus, not actions: a split and a bonus
  on one day count once, as their product. A source giving two different actions of one kind for a stock-day is noted, and its
  first one counts, as in the store.
- **verify holds the writer lock** for its whole run. Started while an update or backfill runs, it exits 2 (busy). An update
  that starts while verify runs exits busy too; the scheduled one reports that as 0 and a later trigger catches up. The
  evening's retries stop at 23:30, so run verify outside 20:30 to 23:30, or the next update waits for the next start-up,
  log-on or the next day's 20:30 run.

## 8a. Splits, demergers and crashes

A split that only the prices show is a guess: a 33% crash looks the same. The update stores one only when a source lists it, the news
confirms it (`doc/news/guide.md`), or the move is 2.5 times or more and nobody calls it a crash (news ADR 0001). On the day a liquid stock moves over
30% with nothing to explain it, the update asks the news what it was. Each answer is in the run's summary and in the issues.

**A store filled before 25 December 2026** holds guesses made without this check. Once, outside 20:30 to 23:30:

```
md update                               migrates the store to schema 4
md backfill --from 2009-10-17           adds the special sessions NSE's holiday list lacks, and missing index days
md recheck-actions                      lists what it would change; writes nothing
md recheck-actions --apply              writes it
```

`recheck-actions` takes some minutes: it reads NSE's list again from 2007 and asks the news about each liquid stock's guess that the
list does not explain. Read its list first. A guess the news could not be asked about (`not asked: ...`) is kept and
listed as `keep`; run the recheck again once the news answers. An action the portfolio has
already recorded is not changed there; run `portfolio verify` and look at the next sync's lines.

When no source has an action you know of:

```
md add-action SYMBOL 2026-04-30 demerger        the ratio is measured from the stored prices
md add-action SYMBOL 2026-04-30 split 1.5       new shares for each old one; also bonus, and dividend with Rs a share
```

Its source is `owner`, which nothing replaces. A stored split or bonus of that day goes. An entry that can't be right is refused with one
line and exit 1, and nothing is written:

- a day that is no trading session (special sessions, such as Sunday 2026-02-01, are sessions), after the last stored session, or with
  no stored price of the stock before it;
- a size that is no finite number, or a ratio that changes nothing (1); a bonus below 1 (a consolidation is a `split` below 1, 0.1 for 10:1);
- a split beyond 1000 to 1 either way, or a bonus or demerger beyond 100. The widest real ones of 2007 to 2026 are a 1000:1 consolidation,
  1:100 splits of gold funds, a bonus of 23 and a demerger of 20;
- a dividend at or above the last close before the ex-date (AURUM's Rs 974 on a close of Rs 985.65 is taken);
- a split, bonus or demerger the stored prices don't show: from the last close before the day to that day's prices (the next day it
  traded, when it did not) they must move at least half the way to the ratio, and not half as far again past it, and lie
  within a factor of 1.5 of it (a 10-for-1 split typed as 100, or one of 5 typed as 10, is refused). An entry for something
  that never happened would move every earlier price, and hide a stop sale that is due. A few true ones don't show (32 of the 1,580 stored):
  check the company's notice, then add `--confirm`. A split and a bonus of one day go in as one split, their ratios multiplied (EASEMYTRIP
  2022-11-21: a 1:2 split and a 3:1 bonus, `split 8`), since an entry replaces the day's other split or bonus.

An entry stored before these rules is named by `md check` and `md status` (`Wrong entry`); storing a right one for the stock drops it.

## 9. Where to look when something is wrong

The scheduled task reports busy and behind to Task Scheduler as 0, because a restart can't fix either. So Task Scheduler's
"Last Run Result" says little. Look here instead:

1. **`md status`**: the verdict, the last run and why it is behind or failed.
2. **The run log**, `<home>\logs\marketdata_<command>_<YYYY-MM-DD>.log` (one file per command and IST day, e.g.
   `marketdata_update_2026-12-14.log`). `update`, `backfill`, `verify`, `import-tri`, `clear-refusal`, `recheck-actions` and `add-action` append to theirs: a
   "started" line, each step's start and end ("step dailyBars: started", "step dailyBars: done in 812 s"), a long pass's
   count of items started at most once a minute ("dailyBars: 1200 of 4747 (2012-07-03)"), the summary, the real exit code
   (and "reported to Task Scheduler as 0" when that differs), and the traceback of anything unexpected, which the console
   shows as one line. A config or credentials file that fails to load
   is logged there too. `check`, `status` and `schedule` write no log: an unexpected error's traceback follows its one line on
   the console (as it does when a log can't be opened), so copy it from there. Older versions wrote
   one `marketdata.log`; it is no longer written and can be deleted.
3. **The mail**, when it is set (section 11): one digest a night, plus one each time a run's status changes.

Two things to know about the log:

- **A "started" line with no exit line after it** means the run was stopped before it ended: Task Scheduler's 4-hour limit, a
  power cut, or the process was killed. Nothing is half-written; the next run catches up and takes the lock over.
- **One file a day.** A new file starts each IST day; old ones are kept until you delete them. Two runs on one day (a second
  one exits busy) append to the same file.

## 10. After a pull

**After a pull that brings the preference-bonus fix**, a store whose corporate actions were already fetched must be filled
fresh: delete `marketdata.duckdb` and run `md backfill` (section 5).

**Run `md update` once after a pull that brings a schema migration.** A new migration is a new
`marketdata\storage\schema_NNN_*.sql` file. Until an update migrates the store, every reader refuses with "the store at ... is
at schema N, this code needs M: run python -m marketdata update once to migrate it": `status`, `check`, the live stages, the
backtest and HPO.

## 11. Config

The packaged defaults are `marketdata\config.json`. To change them, write a JSON file with only the keys you change, outside
the repo, and set `MARKETDATA_CONFIG` to its full path. An unknown key, or a source name in a `sources.<data set>.order` that no
source has (`nse_file` for `nse_files`), is refused (exit 1) so a typo can't be ignored. So is a value that can't be meant, by its key:

- an order that is empty, names a source twice, or names one that does not have the data (`yahoo` has no holidays)
- null for a block or a list; a date that is not `YYYY-MM-DD`; an index named twice; a mail address without `@`
- `lock.readerWaitSeconds` over 3600 or `lock.staleAfterHours` not above 0
- `quality.maxJumpWithoutAction` outside 0.01 to 1, `quality.rejectShareRollback` outside 0 to 1, and a count below 1
- a source's `limits` with a rate of 0, less than one symbol a call, or an hourly budget of 0 (null means no budget)

The mail block, for example:

```json
{ "mail": { "smtpHost": "smtp.example.com", "smtpPort": 587, "sender": "you@example.com", "recipients": ["you@example.com"] } }
```

### The live cap buckets

`liveBuckets` holds the Large, Mid and Small cap rules (`minInceptionDays`, and `capBuckets` of `name`, `minMarketCap` in rupees and
`topN`, highest first). The Engine's universe, the risk manager's per-bucket limits and the backtest's band sizes all read them
through `marketdata.api` (`live_bucket_rules`, `MarketData.universe("live")`), so one change moves all three. They moved here from
the Engine's `app/config/config.json` filter block on 28 Dec 2026, values unchanged; a bad bucket (topN 0, a repeated name or
`minMarketCap`, an empty list) fails the config load, naming the file and the key.

### Change the source order

After `verify`, put the order you choose in the overlay and mark it chosen:

```json
{ "sources": {
    "dailyBars": { "order": ["nse_files", "yahoo", "smartapi"], "chosen": true },
    "indexBars": { "order": ["nse_files", "yahoo", "smartapi"], "chosen": true }
} }
```

The first source is asked first; the next ones are asked for what is still missing. `summary.md` ends with a block to paste.
`md status` shows the configured order and marks a source skipped after a refused login. A name that is not a known
source (`nse_files`, `nse_site`, `smartapi`, `yahoo`, `niftyindices`) fails the config load, naming the file, the data set and
the source. A source whose credentials are not set is left out with one run-log line.

### Add a source in 5 steps

1. **Write the provider** in `marketdata\providers\<name>.py`. Give it `name`, `limits` and `credentials`, and implement only
   the ports it can serve (`marketdata\core\ports.py`). Make its calls through `providers\http.py`'s `HttpClient`, which paces
   them, counts rate limits for the breaker and logs each call.
2. **Register it**: add the name to `SOURCE_NAMES` in `marketdata\config.py`, and a `limits.<name>` block (calls a second,
   minimum gap, symbols a call, history start, hourly budget) to `marketdata\config.json`.
3. **Build it** in `config.build_sources`, next to the others. Leave it out when its credentials are not set.
4. **Test it offline**: write `tests\marketdata\test_<name>.py` that calls `tests\marketdata\contract.py`'s `check_<port>` for
   each port it claims, on recorded answers under `tests\marketdata\fixtures\`. No test opens a socket. `SymbolChanges` and
   `ContractMaster` have no `check_` function yet: test those ports' answers in the provider's own test.
5. **Use it**: add its name to the data sets' orders (section above), run `md verify --sources <name>,...` to measure it, and
   `md status` to see the order.

Futures and options take the same steps plus two config blocks; see architecture.md, section 9.

## 12. For code that reads the store

- Open it with `MarketData.open()` (`marketdata\api.py`). The app goes through `app\shared\market.py`, the backtest through
  `backtest\data.py`, the portfolio through `portfolio\adapters\marketdata.py` and the risk manager through
  `risk\adapters\marketdata.py`; `backtest\surv_proxy.py` opens it itself.
- A `MarketData` holds no connection between calls, so it can stay open while the update writes.
- **`with md.reading():` is for seconds, not hours.** It holds one read connection across a block of calls, and the update
  waits while it is held. Use it to batch a loop of small reads, never around a long computation.
- A reader that meets a write waits up to `lock.readerWaitSeconds` (120 s), then gets `Busy`.
- **ASM names sit under LT.** The store keeps each ASM name's stage but not its long-term or short-term term, so the Risk
  Manager's lists put every ASM name under `LT`. The shipped risk config never read a term, so this is what the live digest
  showed before too.

## 13. Exit codes

The codes and what to do on each: CLAUDE.md, [Exit codes](../../CLAUDE.md#exit-codes).
