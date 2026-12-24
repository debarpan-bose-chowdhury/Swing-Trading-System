-- Migration 4: actions may be a demerger (its ratio is the price before / after; the share count stays). DuckDB can't alter a CHECK,
-- so the table is rebuilt with every row it held.
ALTER TABLE actions RENAME TO actions_before_004;
CREATE TABLE actions (
    instrument_id BIGINT NOT NULL,
    ex_date DATE NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('split', 'bonus', 'dividend', 'demerger')),
    ratio DOUBLE,
    amount DOUBLE,
    source TEXT NOT NULL,
    first_seen DATE NOT NULL,  -- point in time: hidden from as-of reads before this day
    PRIMARY KEY (instrument_id, ex_date, kind)
);
INSERT INTO actions SELECT instrument_id, ex_date, kind, ratio, amount, source, first_seen FROM actions_before_004;
DROP TABLE actions_before_004;
