-- Migration 1: the market data store (spec section 6.5). Every table is keyed by instrument_id, which the store assigns; symbol and
-- ISIN history live in instruments and symbol_links. Dates are DATE; reads return them as ISO text.

CREATE TABLE meta (key VARCHAR PRIMARY KEY, value VARCHAR NOT NULL);

CREATE TABLE instruments (
    instrument_id BIGINT PRIMARY KEY,
    kind VARCHAR NOT NULL CHECK (kind IN ('equity', 'index', 'future', 'option')),
    segment VARCHAR NOT NULL,
    symbol VARCHAR NOT NULL,  -- the current symbol; older ones reach this row through symbol_links
    underlying_id BIGINT,
    expiry DATE,
    strike DOUBLE,
    option_type VARCHAR CHECK (option_type IN ('CE', 'PE')),
    lot_size INTEGER,
    tick_size DOUBLE,
    isin VARCHAR,
    series VARCHAR,
    name VARCHAR,
    listed DATE,
    delisted DATE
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
    source VARCHAR NOT NULL,
    first_seen DATE NOT NULL,  -- earliest day the store knew this row
    PRIMARY KEY (instrument_id, date)
);

CREATE TABLE actions (
    instrument_id BIGINT NOT NULL,
    ex_date DATE NOT NULL,
    kind VARCHAR NOT NULL CHECK (kind IN ('split', 'bonus', 'dividend')),
    ratio DOUBLE,
    amount DOUBLE,
    source VARCHAR NOT NULL,
    first_seen DATE NOT NULL,  -- point in time: hidden from as-of reads before this day
    PRIMARY KEY (instrument_id, ex_date, kind)
);

CREATE TABLE symbol_links (
    old VARCHAR NOT NULL,
    new VARCHAR NOT NULL,
    date DATE NOT NULL,
    source VARCHAR NOT NULL,
    PRIMARY KEY (old, new, date)
);

-- A link that doesn't describe the instrument that held its old symbol before the move (another issuer: add_links refused to merge
-- them, or upsert_instruments gave the old company its own id): that holder's rows stay its own.
CREATE TABLE link_refusals (
    old VARCHAR NOT NULL,
    new VARCHAR NOT NULL,
    date DATE NOT NULL,
    kind VARCHAR NOT NULL,
    instrument_id BIGINT NOT NULL,
    PRIMARY KEY (old, new, date, kind, instrument_id)
);

CREATE TABLE market_caps (
    instrument_id BIGINT NOT NULL,
    date DATE NOT NULL,
    market_cap DOUBLE NOT NULL,
    source VARCHAR NOT NULL,
    PRIMARY KEY (instrument_id, date)
);

CREATE TABLE calendar (
    date DATE PRIMARY KEY,
    status VARCHAR NOT NULL CHECK (status IN ('trading', 'holiday', 'special'))
);

CREATE TABLE surveillance (
    date DATE NOT NULL,
    list VARCHAR NOT NULL,
    instrument_id BIGINT NOT NULL,
    stage VARCHAR,  -- stage or band
    source VARCHAR NOT NULL,
    PRIMARY KEY (date, list, instrument_id)
);

CREATE TABLE tri (
    "index" VARCHAR NOT NULL,
    date DATE NOT NULL,
    value DOUBLE NOT NULL,
    source VARCHAR NOT NULL,
    PRIMARY KEY ("index", date)
);

CREATE TABLE runs (
    run_id BIGINT PRIMARY KEY,
    started TIMESTAMP NOT NULL,  -- UTC
    finished TIMESTAMP NOT NULL,
    status VARCHAR NOT NULL CHECK (status IN ('ok', 'failed', 'partial', 'behind')),  -- from the writes, or set by finish_run; behind stays
    day DATE,
    writes INTEGER NOT NULL,
    failed INTEGER NOT NULL,
    error VARCHAR
);

CREATE SEQUENCE call_ids START 1;

CREATE TABLE calls (
    call_id BIGINT PRIMARY KEY DEFAULT nextval('call_ids'),
    run_id BIGINT NOT NULL,
    ts TIMESTAMP NOT NULL,
    source VARCHAR NOT NULL,
    what VARCHAR NOT NULL,
    ok BOOLEAN NOT NULL,
    rows BIGINT,
    seconds DOUBLE,
    error VARCHAR
);

CREATE SEQUENCE issue_ids START 1;

CREATE TABLE issues (
    issue_id BIGINT PRIMARY KEY DEFAULT nextval('issue_ids'),
    run_id BIGINT NOT NULL,
    logged TIMESTAMP NOT NULL,
    date DATE NOT NULL,  -- the day the issue is about
    kind VARCHAR NOT NULL,
    symbol VARCHAR,  -- text, not an id: an issue may name a symbol the store doesn't know
    source VARCHAR,
    detail VARCHAR NOT NULL
);
