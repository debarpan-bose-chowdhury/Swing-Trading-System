-- Migration 1: the market data store (architecture.md §6). Every table is keyed by instrument_id, which the store assigns; symbol and
-- ISIN history live in instruments and symbol_links. Dates are DATE; reads return them as ISO text.
-- TEXT is DuckDB's VARCHAR with no length limit (DuckDB ignores a VARCHAR(n) length): the same type, reported as VARCHAR.

CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE instruments (
    instrument_id BIGINT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('equity', 'index', 'future', 'option')),
    segment TEXT NOT NULL,
    symbol TEXT NOT NULL,  -- the current symbol; older ones reach this row through symbol_links
    underlying_id BIGINT,
    expiry DATE,
    strike DOUBLE,
    option_type TEXT CHECK (option_type IN ('CE', 'PE')),
    lot_size INTEGER,
    tick_size DOUBLE,
    isin TEXT,
    series TEXT,
    name TEXT,
    listed DATE,
    delisted DATE,
    first_seen DATE NOT NULL  -- the day the store first stored it (the write's day, else today): a reuser's start when listed is unknown
);

CREATE TABLE bars (
    instrument_id BIGINT NOT NULL,
    date DATE NOT NULL,
    open DOUBLE NOT NULL,
    high DOUBLE NOT NULL,
    low DOUBLE NOT NULL,
    close DOUBLE NOT NULL,
    prev_close DOUBLE,
    volume BIGINT NOT NULL,
    value DOUBLE,
    open_interest BIGINT,  -- empty for stocks
    source TEXT NOT NULL,
    first_seen DATE NOT NULL,  -- earliest day the store knew this row
    PRIMARY KEY (instrument_id, date)
);

CREATE TABLE actions (
    instrument_id BIGINT NOT NULL,
    ex_date DATE NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('split', 'bonus', 'dividend')),
    ratio DOUBLE,
    amount DOUBLE,
    source TEXT NOT NULL,
    first_seen DATE NOT NULL,  -- point in time: hidden from as-of reads before this day
    PRIMARY KEY (instrument_id, ex_date, kind)
);

CREATE TABLE symbol_links (
    old TEXT NOT NULL,
    new TEXT NOT NULL,
    date DATE NOT NULL,
    source TEXT NOT NULL,
    refused BOOLEAN NOT NULL DEFAULT false,  -- judged to join two securities: kept, never used to resolve a symbol
    old_held BOOLEAN NOT NULL DEFAULT false,  -- an instrument held old when the link was judged (a later one under old is a reuser)
    new_held BOOLEAN NOT NULL DEFAULT false,  -- an instrument held new when the link was judged
    inferred BOOLEAN NOT NULL DEFAULT false,  -- dated without both sides seen on consecutive sessions: replaced by a link that was
    PRIMARY KEY (old, new, date)
);

CREATE TABLE market_caps (
    instrument_id BIGINT NOT NULL,
    date DATE NOT NULL,
    market_cap DOUBLE NOT NULL,
    source TEXT NOT NULL,
    PRIMARY KEY (instrument_id, date)
);

CREATE TABLE calendar (
    date DATE PRIMARY KEY,
    status TEXT NOT NULL CHECK (status IN ('trading', 'holiday', 'special'))
);

CREATE TABLE surveillance (
    date DATE NOT NULL,
    list TEXT NOT NULL,
    instrument_id BIGINT NOT NULL,
    stage TEXT,  -- stage or band
    source TEXT NOT NULL,
    PRIMARY KEY (date, list, instrument_id)
);

CREATE TABLE tri (
    "index" TEXT NOT NULL,
    date DATE NOT NULL,
    value DOUBLE NOT NULL,
    source TEXT NOT NULL,
    PRIMARY KEY ("index", date)
);

CREATE TABLE runs (
    run_id BIGINT PRIMARY KEY,
    started TIMESTAMP NOT NULL,  -- UTC
    finished TIMESTAMP NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('ok', 'failed', 'partial', 'behind')),  -- from the writes, or set by finish_run; behind stays
    day DATE,
    writes INTEGER NOT NULL,
    failed INTEGER NOT NULL,
    error TEXT
);

CREATE SEQUENCE call_ids START 1;

CREATE TABLE calls (
    call_id BIGINT PRIMARY KEY DEFAULT nextval('call_ids'),
    run_id BIGINT NOT NULL,
    ts TIMESTAMP NOT NULL,
    source TEXT NOT NULL,
    what TEXT NOT NULL,
    ok BOOLEAN NOT NULL,
    rows BIGINT,
    seconds DOUBLE,
    error TEXT
);

CREATE SEQUENCE issue_ids START 1;

CREATE TABLE issues (
    issue_id BIGINT PRIMARY KEY DEFAULT nextval('issue_ids'),
    run_id BIGINT NOT NULL,
    logged TIMESTAMP NOT NULL,
    date DATE NOT NULL,  -- the day the issue is about
    kind TEXT NOT NULL,
    symbol TEXT,  -- text, not an id: an issue may name a symbol the store doesn't know
    source TEXT,
    detail TEXT NOT NULL
);
