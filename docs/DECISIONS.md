# Decisions

Each one: what was chosen, why, and what would change my mind.

### 1. Rules decide, scores only sort
Suggestions are ranked by a score. Whether a payment turns green is decided by explicit gates in `match.decide`, which never look at the score. A finance lead or auditor can read every reason a payment was posted. *Would change if:* the client has years of labelled matches. Then a model could rank better, but the gates would stay.

### 2. An ID is evidence, not proof
Green needs ID, amount and payer to agree. In the test data, a script that trusts "quoted number and amount agree" posts to the wrong customer now and then (numbers in `docs/results.json`). In a ledger, a confident wrong posting costs more than a question.

### 3. An app beside SAP, not code inside it
The matching runs next to SAP and talks to it only through released interfaces, in line with SAP's clean core approach. No SAP modification, no upgrade risk. The Fiori app carries launchpad tile definitions in `manifest.json`. *Would change if:* the client runs an older ECC system without these APIs. The connector would then be IDoc or RFC, and only `integrations/sap*.py` changes.

### 4. Journal Entry - Clearing for the push
The accountant's decision becomes `JournalEntryBulkClearingRequest_In` (SAP_COM_0002): the bank receipt on the G/L side, invoices and credit memos on the customer side. The interface is asynchronous, so "HTTP 202" is not "booked". We read the receipt back and store SAP's document number. That same read makes retries safe: a receipt that is already cleared is never sent again.

What it cannot express stays with a person, and the home page counts it: cash on account (needs a posting, not a clearing), currency differences, invoices with earlier partial payments, and resetting a clearing (FBRA).

### 5. Outbox, not a direct call
The posting and the message to SAP are written in one database transaction. If SAP is down, work continues and messages wait. An accountant's decision is never lost and never half done.

### 6. Safety lives in Postgres
Triggers and row locks stop over-paying an invoice, spending more than was received, or rewriting history, including when two people click at the same moment. A bug in Python cannot get around them.

### 7. Memory is a table, not a model
When an accountant confirms a payer, "this bank account pays for that customer" is stored with name and date, is visible, can be forgotten with one click, and is undone if the match is undone. Memory proves who paid. It never overrides the amount check.

### 8. AI helps the person, never the ledger
Claude can pick among suggestions that already exist and draft a question to the customer. It cannot create a posting. Payment text comes from strangers and could contain instructions, so the design assumes the answer may be manipulated and makes that harmless. Bank account numbers are masked. Off by default, and not measured here.

### 9. Money is integers
Cents in `BIGINT`, everywhere. No floats touch an amount.
