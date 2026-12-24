-- Canonical layer. The engine reads ONLY these views for ERP and CRM data, never
-- the raw tables. Moving from SAP to NetSuite means rewriting this file.

CREATE VIEW v_customer AS
SELECT k.kunnr AS customer, k.name1 AS name, k.land1 AS country, k.stceg AS vat_id
FROM erp_kna1 k;

CREATE VIEW v_customer_bank AS
SELECT kunnr AS customer, iban FROM erp_knbk;

CREATE VIEW v_alternative_payer AS
SELECT bukrs AS company, kunnr AS customer, knrzb AS payer
FROM erp_knb1 WHERE knrzb IS NOT NULL;

CREATE VIEW v_item AS
SELECT b.bukrs || '/' || b.belnr || '/' || b.gjahr || '/' || b.buzei AS item_id,
       b.bukrs AS company, b.belnr, b.gjahr, b.buzei,
       b.kunnr AS customer, b.xblnr AS invoice_no, b.waers AS currency,
       CASE b.blart WHEN 'DG' THEN 'CREDIT_MEMO' ELSE 'INVOICE' END AS kind,
       CASE b.shkzg WHEN 'S' THEN b.wrbtr ELSE -b.wrbtr END AS amount,
       b.budat AS posted_on,
       b.zfbdt + b.zbd1t::int AS discount_until,
       b.zbd1p AS discount_bp,
       b.zfbdt + b.zbd3t::int AS due_on,
       o.po_number,
       COALESCE(a.settled, 0)::bigint AS settled,
       CASE b.shkzg WHEN 'S' THEN b.wrbtr ELSE -b.wrbtr END - COALESCE(a.settled, 0)::bigint AS open_amount
FROM erp_bsid b
LEFT JOIN erp_vbrk v ON v.vbeln = b.xblnr
LEFT JOIN crm_order o ON o.order_number = v.zuonr
LEFT JOIN (SELECT bukrs, belnr, gjahr, buzei, SUM(cash + writeoff) AS settled
           FROM application WHERE belnr IS NOT NULL
           GROUP BY bukrs, belnr, gjahr, buzei) a
       ON (a.bukrs, a.belnr, a.gjahr, a.buzei) = (b.bukrs, b.belnr, b.gjahr, b.buzei);

-- Products on each invoice, with both the ERP text and the CRM commercial name.
CREATE VIEW v_invoice_product AS
SELECT p.vbeln AS invoice_no, m.matnr AS material, m.maktx AS erp_name,
       c.name AS crm_name, p.fkimg AS quantity, p.netwr AS net_amount
FROM erp_vbrp p
JOIN erp_mara m ON m.matnr = p.matnr
LEFT JOIN crm_product c ON c.sap_material = p.matnr;

-- Answer 1 for the accountant: which invoices are paid, and by which bank line?
CREATE VIEW v_invoice_status AS
SELECT i.item_id, i.company, i.customer, c.name AS customer_name, i.kind, i.invoice_no,
       i.currency, i.amount, i.settled, i.open_amount, i.due_on,
       CASE WHEN i.open_amount = 0 THEN 'PAID'
            WHEN i.settled <> 0 THEN 'PARTIAL' ELSE 'OPEN' END AS status,
       ARRAY(SELECT a.line_id FROM application a
             WHERE (a.bukrs, a.belnr, a.gjahr, a.buzei) = (i.company, i.belnr, i.gjahr, i.buzei)
             GROUP BY a.line_id HAVING SUM(a.cash + a.writeoff) <> 0 ORDER BY 1) AS paid_by_bank_lines
FROM v_item i JOIN v_customer c USING (customer);

-- Answer 2: what happened to every incoming payment on the bank statement?
CREATE VIEW v_bank_line_status AS
SELECT l.line_id, s.bukrs AS company, s.booking_date, l.amount, l.currency,
       l.payer_name, l.payer_iban, l.remittance, l.booked_amount, l.booked_currency,
       COALESCE(d.status, 'NOT_PROCESSED') AS status, d.rule, d.decided_by,
       CASE WHEN d.status IN ('AUTO_MATCHED','CONFIRMED') THEN 'green'
            WHEN d.status = 'NOT_CUSTOMER' THEN 'closed' ELSE 'red' END AS flag,
       ARRAY(SELECT b.xblnr FROM application a JOIN erp_bsid b
              ON (a.bukrs, a.belnr, a.gjahr, a.buzei) = (b.bukrs, b.belnr, b.gjahr, b.buzei)
             WHERE a.line_id = l.line_id GROUP BY b.xblnr HAVING SUM(a.cash) <> 0 ORDER BY 1) AS invoices,
       l.amount - COALESCE((SELECT SUM(cash) FROM application a WHERE a.line_id = l.line_id), 0)::bigint
           AS unapplied
FROM bank_line l JOIN bank_statement s USING (statement_id)
LEFT JOIN line_decision d USING (line_id)
WHERE l.direction = 'CRDT';

-- Control: every cent received is applied, waiting for a person, or not ours.
CREATE VIEW v_control_total AS
SELECT company, currency, COUNT(*) AS payments, SUM(amount)::bigint AS received,
       SUM(amount - unapplied)::bigint AS applied,
       SUM(CASE WHEN status = 'NOT_CUSTOMER' THEN unapplied ELSE 0 END)::bigint AS not_customer,
       SUM(CASE WHEN status IN ('NEEDS_REVIEW','NOT_PROCESSED') THEN unapplied ELSE 0 END)::bigint AS waiting,
       SUM(CASE WHEN status IN ('AUTO_MATCHED','CONFIRMED') THEN unapplied ELSE 0 END)::bigint AS unexplained
FROM v_bank_line_status GROUP BY company, currency;
