-- What the solution itself writes. Nothing here changes the ERP tables.

CREATE TABLE account_xref (        -- which CRM account is which ERP customer
    account_id TEXT PRIMARY KEY REFERENCES crm_account(id),
    kunnr TEXT NOT NULL REFERENCES erp_kna1(kunnr),
    method TEXT NOT NULL CHECK (method IN ('LINK','VAT','NAME'))
);

CREATE TABLE payer_alias (         -- the memory: "this bank account pays for this customer"
    iban TEXT NOT NULL,
    kunnr TEXT NOT NULL REFERENCES erp_kna1(kunnr),
    learned_from TEXT NOT NULL REFERENCES bank_line(line_id),
    confirmed_by TEXT NOT NULL,
    confirmed_on DATE NOT NULL,    -- business date of the payment it was learned from
    active BOOLEAN NOT NULL DEFAULT TRUE,
    PRIMARY KEY (iban, kunnr)
);

CREATE TABLE line_decision (       -- current state of every incoming payment
    line_id TEXT PRIMARY KEY REFERENCES bank_line(line_id),
    status TEXT NOT NULL CHECK (status IN
        ('AUTO_MATCHED','NEEDS_REVIEW','CONFIRMED','NOT_CUSTOMER')),
    matched_by TEXT CHECK (matched_by IN ('ID','ACCOUNT','MEMORY','PERSON')),
    rule TEXT NOT NULL,            -- policy rule that decided it
    reasons JSONB NOT NULL,        -- shown to the accountant
    decided_by TEXT NOT NULL
);

CREATE TABLE proposal (            -- ranked suggestions, kept as evidence
    line_id TEXT NOT NULL REFERENCES bank_line(line_id),
    rank INTEGER NOT NULL,
    score INTEGER NOT NULL,
    body JSONB NOT NULL,           -- rows, fit, identity, reasons
    PRIMARY KEY (line_id, rank)
);

-- Append-only. A reversal is a new row with the opposite sign.
CREATE TABLE application (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    line_id TEXT NOT NULL REFERENCES bank_line(line_id),
    kunnr TEXT NOT NULL REFERENCES erp_kna1(kunnr),
    -- NULL item = cash on account for the customer, no invoice cleared
    bukrs TEXT, belnr TEXT, gjahr BIGINT, buzei BIGINT,
    cash BIGINT NOT NULL,          -- signed: negative for credit memos
    writeoff BIGINT NOT NULL DEFAULT 0,
    writeoff_reason TEXT CHECK (writeoff_reason IN ('CASH_DISCOUNT','BANK_FEE')),
    reverses BIGINT UNIQUE REFERENCES application(id),
    posted_by TEXT NOT NULL,
    FOREIGN KEY (bukrs, belnr, gjahr, buzei)
        REFERENCES erp_bsid (bukrs, belnr, gjahr, buzei),
    CHECK (num_nulls(bukrs, belnr, gjahr, buzei) IN (0, 4)),
    CHECK ((writeoff = 0) = (writeoff_reason IS NULL))
);
CREATE INDEX ix_app_item ON application (bukrs, belnr, gjahr, buzei);
CREATE INDEX ix_app_line ON application (line_id);

CREATE TABLE audit_log (
    seq BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    line_id TEXT,
    detail JSONB NOT NULL
);

-- Messages to SAP. Written in the same transaction as the
-- posting, so we can never post without telling SAP, or the other way round.
CREATE TABLE sap_outbox (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    message_id TEXT NOT NULL UNIQUE,
    payload JSONB NOT NULL,
    -- PENDING: to send. SENT: SAP accepted the message, result not known yet.
    -- BOOKED: we read the clearing document back from SAP. REJECTED: SAP or the network said no.
    -- HELD: needs a manual step in SAP, last_error says which. CANCELLED: undone before it was sent.
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING','SENT','BOOKED','REJECTED','HELD','CANCELLED')),
    attempts INTEGER NOT NULL DEFAULT 0,
    sap_document TEXT,
    last_error TEXT,
    line_id TEXT NOT NULL REFERENCES bank_line(line_id)
);

CREATE INDEX ix_outbox_line ON sap_outbox (line_id);

-- Guard rails live in the database, so a bug in the Python cannot break them.
CREATE FUNCTION forbid_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '% is append-only', TG_TABLE_NAME USING ERRCODE = 'integrity_constraint_violation';
END $$;
CREATE TRIGGER application_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON application
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_change();
CREATE TRIGGER audit_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON audit_log
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_change();

CREATE FUNCTION check_application() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    item erp_bsid;
    pay  bank_line;
    company TEXT;
    settled BIGINT;
    open_amount BIGINT;
BEGIN
    -- Row locks make this safe when two people clear the same invoice at once.
    SELECT * INTO pay FROM bank_line WHERE line_id = NEW.line_id FOR UPDATE;
    IF pay.direction <> 'CRDT' THEN
        RAISE EXCEPTION 'not an incoming payment' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF NEW.belnr IS NOT NULL THEN
        SELECT * INTO item FROM erp_bsid b
         WHERE (b.bukrs, b.belnr, b.gjahr, b.buzei) = (NEW.bukrs, NEW.belnr, NEW.gjahr, NEW.buzei) FOR UPDATE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'unknown item' USING ERRCODE = 'integrity_constraint_violation';
        END IF;
        SELECT s.bukrs INTO company FROM bank_statement s WHERE s.statement_id = pay.statement_id;
        IF item.kunnr <> NEW.kunnr OR item.waers <> pay.currency OR item.bukrs <> company THEN
            RAISE EXCEPTION 'customer, currency or company code mismatch' USING ERRCODE = 'integrity_constraint_violation';
        END IF;
        SELECT COALESCE(SUM(cash + writeoff), 0) + NEW.cash + NEW.writeoff INTO settled FROM application a
         WHERE (a.bukrs, a.belnr, a.gjahr, a.buzei) = (NEW.bukrs, NEW.belnr, NEW.gjahr, NEW.buzei);
        open_amount := CASE item.shkzg WHEN 'S' THEN item.wrbtr ELSE -item.wrbtr END;
        IF settled NOT BETWEEN LEAST(0, open_amount) AND GREATEST(0, open_amount) THEN
            RAISE EXCEPTION 'invoice % is already settled or would be over-applied', item.xblnr USING ERRCODE = 'integrity_constraint_violation';
        END IF;
    END IF;
    -- We never hand out more cash than the bank received.
    IF (SELECT COALESCE(SUM(cash), 0) + NEW.cash FROM application WHERE line_id = NEW.line_id) > pay.amount THEN
        RAISE EXCEPTION 'payment over-spent' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER application_check BEFORE INSERT ON application
    FOR EACH ROW EXECUTE FUNCTION check_application();
