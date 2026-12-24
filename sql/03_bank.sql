-- Bank statements, parsed from ISO 20022 camt.053 files.
-- Rough SAP equivalents: bank_statement = FEBKO, bank_line = FEBEP + FEBRE.

CREATE TABLE bank_statement (
    statement_id TEXT PRIMARY KEY,
    bukrs TEXT NOT NULL REFERENCES erp_t001(bukrs),
    iban TEXT NOT NULL,
    booking_date DATE NOT NULL,
    currency TEXT NOT NULL,
    opening BIGINT NOT NULL,
    closing BIGINT NOT NULL,
    file_sha256 TEXT NOT NULL UNIQUE
);

CREATE TABLE bank_line (
    line_id TEXT PRIMARY KEY,      -- the bank's own reference
    statement_id TEXT NOT NULL REFERENCES bank_statement(statement_id),
    direction TEXT NOT NULL CHECK (direction IN ('CRDT','DBIT')),
    booked_amount BIGINT NOT NULL CHECK (booked_amount > 0),
    booked_currency TEXT NOT NULL,
    -- What the payer instructed. Differs from booked only for FX payments.
    amount BIGINT NOT NULL CHECK (amount > 0),
    currency TEXT NOT NULL,
    payer_name TEXT NOT NULL,
    payer_iban TEXT,
    remittance TEXT NOT NULL
);
CREATE INDEX ix_line_statement ON bank_line (statement_id);

CREATE TABLE fx_rate (             -- ECB reference rates, from the Frankfurter API
    day DATE NOT NULL,
    base TEXT NOT NULL,
    quote TEXT NOT NULL,
    rate NUMERIC(18,8) NOT NULL CHECK (rate > 0),
    PRIMARY KEY (day, base, quote)
);
