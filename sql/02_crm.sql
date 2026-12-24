-- CRM extract, Salesforce-style. The CRM knows things the ERP does not:
-- who owns whom (ParentId), trading names, and customer PO numbers.

CREATE TABLE crm_account (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    tradestyle TEXT,               -- trading name
    parent_id TEXT REFERENCES crm_account(id) DEFERRABLE INITIALLY DEFERRED,
    billing_country TEXT NOT NULL,
    vat_id TEXT,
    erp_customer_number TEXT       -- link to KNA1, often missing. Not a FK on purpose.
);

CREATE TABLE crm_contact (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES crm_account(id),
    name TEXT NOT NULL,
    email TEXT NOT NULL,
    role TEXT NOT NULL
);

CREATE TABLE crm_product (
    id TEXT PRIMARY KEY,
    product_code TEXT NOT NULL,
    name TEXT NOT NULL,            -- commercial name, differs from the ERP text
    sap_material TEXT              -- link to MARA
);

CREATE TABLE crm_order (
    id TEXT PRIMARY KEY,
    order_number TEXT NOT NULL UNIQUE,
    account_id TEXT NOT NULL REFERENCES crm_account(id),
    po_number TEXT,
    effective_date DATE NOT NULL,
    total_amount BIGINT NOT NULL,
    currency TEXT NOT NULL
);

CREATE TABLE crm_order_item (
    order_id TEXT NOT NULL REFERENCES crm_order(id),
    line BIGINT NOT NULL,
    product_id TEXT NOT NULL REFERENCES crm_product(id),
    quantity BIGINT NOT NULL,
    amount BIGINT NOT NULL,
    PRIMARY KEY (order_id, line)
);
