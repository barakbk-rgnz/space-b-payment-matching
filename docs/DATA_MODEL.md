# Data model

Raw tables keep SAP and Salesforce names, so people from those systems recognise them. The matcher reads only the views in `sql/05_views.sql`. Moving to another ERP, NetSuite for example, means a new connector and new view definitions, not a new matcher.

| Table | SAP origin | Holds |
|---|---|---|
| `erp_t001`, `erp_t012k` | T001, T012K | Company codes and our own bank accounts |
| `erp_kna1`, `erp_knb1` | KNA1, KNB1 | Customers, and `KNRZB` = alternative payer |
| `erp_knbk` | KNBK | Known bank accounts per customer (30% missing on purpose) |
| `erp_mara` | MARA/MAKT | Spaceship parts |
| `erp_vbrk`, `erp_vbrp` | VBRK, VBRP | Invoices and their lines |
| `erp_bsid` | BSID | Open customer items: invoices and credit memos |

| Table | Salesforce origin | What it adds |
|---|---|---|
| `crm_account` | Account | `ParentId` (who owns whom), trading names |
| `crm_order`, `crm_order_item` | Order, OrderItem | The customer's PO number |
| `crm_product`, `crm_contact` | Product2, Contact | Commercial part names, who to ask |

**How the systems connect:** Order number = `VBRK-ZUONR` links a PO to an invoice. `Account.ERP_Customer_Number__c` links customers, with VAT ID and then exact name + country as fallback.

**What we write:** `line_decision` (the flag), `proposal` (suggestions), `application` (append-only postings), `payer_alias` (the memory), `sap_outbox` (messages to SAP), `audit_log`.

## Simplifications against real SAP
- In S/4HANA, BSID is a compatibility view over ACDOCA. The connector reads the released API, not the table.
- The IBAN sits directly in `erp_knbk`. SAP keeps it in TIBAN, and the API returns it together.
- Billing number and invoice reference (`XBLNR`) are the same here. Many clients differ.
- Cash discount has one step (`ZBD1T`, `ZBD1P`), net days are always in `ZBD3T`. SAP allows two discount steps.
- Every receipt is assumed to be posted to one G/L clearing account by SAP's bank statement run, with the bank's reference in the assignment field.
- No tax correction on cash discount, no dunning, no special G/L items.
