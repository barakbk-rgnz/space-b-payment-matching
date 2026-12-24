-- ERP extract, SAP-style. Table and field names follow SAP FI/SD so a finance
-- reader recognises them. This is a small subset, not a copy of the SAP schema:
-- see docs/DATA_MODEL.md for every simplification.
-- All amounts are BIGINT minor units (cents, pence).

CREATE TABLE erp_t001 (            -- company codes
    bukrs TEXT PRIMARY KEY,
    butxt TEXT NOT NULL,
    waers TEXT NOT NULL
);

CREATE TABLE erp_t012k (           -- our own bank accounts
    bukrs TEXT NOT NULL REFERENCES erp_t001(bukrs),
    hbkid TEXT NOT NULL,
    iban  TEXT NOT NULL UNIQUE,
    waers TEXT NOT NULL,
    PRIMARY KEY (bukrs, hbkid)
);

CREATE TABLE erp_kna1 (            -- customer master, general
    kunnr TEXT PRIMARY KEY CHECK (length(kunnr) = 10),
    name1 TEXT NOT NULL,
    ort01 TEXT,
    land1 TEXT NOT NULL,
    stceg TEXT                     -- VAT id, often missing
);

CREATE TABLE erp_knb1 (            -- customer master, company code
    kunnr TEXT NOT NULL REFERENCES erp_kna1(kunnr),
    bukrs TEXT NOT NULL REFERENCES erp_t001(bukrs),
    knrzb TEXT REFERENCES erp_kna1(kunnr),   -- alternative payer
    PRIMARY KEY (kunnr, bukrs)
);

CREATE TABLE erp_knbk (            -- customer bank details, incomplete in real life
    kunnr TEXT NOT NULL REFERENCES erp_kna1(kunnr),
    iban  TEXT NOT NULL,
    koinh TEXT,                    -- account holder
    PRIMARY KEY (kunnr, iban)
);

CREATE TABLE erp_mara (            -- material master
    matnr TEXT PRIMARY KEY,
    maktx TEXT NOT NULL
);

CREATE TABLE erp_vbrk (            -- billing document header
    vbeln TEXT PRIMARY KEY,
    bukrs TEXT NOT NULL REFERENCES erp_t001(bukrs),
    fkdat DATE NOT NULL,
    kunrg TEXT NOT NULL REFERENCES erp_kna1(kunnr),   -- payer on the invoice
    waerk TEXT NOT NULL,
    netwr BIGINT NOT NULL,
    mwsbk BIGINT NOT NULL,
    zuonr TEXT                     -- assignment: carries the CRM order number
);

CREATE TABLE erp_vbrp (            -- billing document items
    vbeln TEXT NOT NULL REFERENCES erp_vbrk(vbeln),
    posnr BIGINT NOT NULL,
    matnr TEXT NOT NULL REFERENCES erp_mara(matnr),
    fkimg BIGINT NOT NULL,
    netwr BIGINT NOT NULL,
    PRIMARY KEY (vbeln, posnr)
);

CREATE TABLE erp_bsid (            -- customer open items (sub-ledger)
    bukrs TEXT NOT NULL REFERENCES erp_t001(bukrs),
    belnr TEXT NOT NULL,
    gjahr BIGINT NOT NULL,
    buzei BIGINT NOT NULL,
    kunnr TEXT NOT NULL REFERENCES erp_kna1(kunnr),
    blart TEXT NOT NULL,           -- RV billing, DG credit memo
    shkzg TEXT NOT NULL CHECK (shkzg IN ('S','H')),   -- S debit, H credit
    bldat DATE NOT NULL,
    budat DATE NOT NULL,
    waers TEXT NOT NULL,
    wrbtr BIGINT NOT NULL CHECK (wrbtr > 0),
    xblnr TEXT NOT NULL,           -- number printed on the customer's invoice
    zfbdt DATE NOT NULL,           -- baseline date
    zbd1t BIGINT NOT NULL,        -- cash discount days
    zbd1p BIGINT NOT NULL,        -- cash discount, basis points (200 = 2.00%)
    zbd3t BIGINT NOT NULL,        -- net days
    PRIMARY KEY (bukrs, belnr, gjahr, buzei)
);
CREATE INDEX ix_bsid_kunnr ON erp_bsid (bukrs, kunnr);
CREATE INDEX ix_bsid_xblnr ON erp_bsid (xblnr);
