# Space B: payment matching for SAP

Space B sells spaceship parts. Every day an accountant opens the bank statement and works out which customer paid which invoice. It takes four hours, because payments arrive with no invoice number, a wrong one, or from a company nobody recognises.

This is a Fiori app beside SAP that does the clear cases, asks about the rest, learns from the answers, and books the result in SAP.

**[Live demo](https://space-b-payments-vplt.onrender.com)** (access key on request, first load takes about a minute) · Runs on Render, with Postgres on Neon

![Accepting a red payment and seeing it booked in SAP](docs/img/demo.gif)

## What it does

| | |
|---|---|
| 🟢 **ID found** | Invoice or order number, amount and payer all agree: green flag |
| 🟢 **No ID** | Finds the customer from who paid (bank account, account name, group company), then the invoice from the amount |
| 🧠 **Memory** | Every confirmation is remembered: "this account pays for that customer", with name and date. Next month it matches alone |
| 🔴 **Unclear** | Red flag with the reason in plain words and ranked suggestions. One click to accept |
| ⬆️ **SAP** | Decisions go to SAP as *Journal Entry - Clearing*. SAP's document number is read back and shown |
| 🏠 **Home page** | Green and red totals, why, and drill down to a single payment and its full history |

## What happens to the four hours?

My estimate is **about half an hour**. At 30 payments a day, four hours is 8 minutes each. With the measured rates below, about 20 payments need no work, 8 need a one-minute check of the first suggestion, and 2 still take the full 8 minutes. The payment count and the one minute are assumptions. The first morning with the accountant would replace them with real ones.

![Home page](docs/img/home.png)

## Does it hold?

Measured on payments the matcher had never seen, from 10 generated data sets of two months each. The rules were frozen before this run:

| | Normal mix | Harder mix |
|---|---|---|
| Payments | 13,200 | 13,200 |
| Green without a person | 65% | 58% |
| **Wrong green flags** | **0** | **1** |
| Red: right answer is the first suggestion | 80% | 80% |
| Red: right answer is in the top five | 94% | 94% |

**The one wrong green:** a holding company paid for a subsidiary, with no invoice number, the CRM did not link the two, and the holding had an open invoice for exactly the same amount. Nothing in the data gives that away. It is the reason for the daily sample check in the rollout plan.

**The best a simple script could do:** posting whenever the quoted number and the amount agree got 111 of 5,440 wrong on the same data. That is why green needs the payer to agree too.

**What the checks are worth** (harder mix, where the difficult cases come three times as often):

| Harder mix | Green | Wrong greens |
|---|---|---|
| Everything on | 57.7% | 1 |
| Without "only one combination fits" | 63.8% | 346 |
| Without CRM group structure | 55.9% | 3 |
| Without the payer check | 61.9% | 2 |
| Without memory | 54.4% | 2 |

The uniqueness check carries most of the safety. The payer check alone changes little here, partly because a quoted invoice of another customer is already stopped by its own rule. Memory adds about 3 points of green.


**Read this before trusting the numbers:** the data is generated, by me. It proves the logic holds in 23 situations I could think of, not that it will hit the same rate at a real client. Zero wrong in 13,200 is about 8,600 green flags, which still allows a true error rate of up to roughly 1 in 2,900. The first real step would be [replaying three months of closed payments](docs/DISCOVERY.md).

## Run it

Needs Python 3.11+ and Docker (or any Postgres).

```bash
make install db demo      # then open http://127.0.0.1:8000, access key: demo
make test                 # 78 tests, needs the database
```

Things to try: open a red payment and accept it, watch it get a SAP document number, undo it, and look at *Learned payers*. The API is documented at `/docs`, where *Authorize* takes the same access key.

## How it works

```mermaid
flowchart LR
  SAP[SAP S/4HANA] -- OData --> S[Sync]
  SF[Salesforce] -- REST --> S
  BANK[Bank] -- camt.053 --> M
  S --> DB[(Postgres)]
  DB <--> M[Matcher]
  M -- green --> O[Outbox]
  M -- red --> F[Fiori app]
  F -- accountant decides --> O
  F -. remembers payer .-> DB
  O -- SOAP: Journal Entry Clearing --> SAP
```

| Integration | What makes it solid |
|---|---|
| **SAP read** (OData V2) | Client and server paging, retries, incremental upsert |
| **SAP write** (SOAP, asynchronous) | Outbox, read-back, safe retries. In the test, 1 in 10 answers is lost on purpose and nothing is booked twice |
| **Salesforce** (REST, OAuth) | Token renewal mid-run, cursor paging, completeness check |
| **Bank** (ISO 20022 camt.053) | Balance check, gap detection, same file twice changes nothing |
| **ECB rates** (Frankfurter API) | Real and live, no key: `python -m cashapp fx` |
| **Claude** (optional) | Picks among existing suggestions and drafts a question to the customer. Cannot post |
| **REST API** (FastAPI) | Same endpoints for the app, launchpad tiles and other systems |

SAP and Salesforce are played by a [simulator](src/cashapp/mock/app.py) that throttles, expires tokens and loses answers. Service and field names follow the vendors' published documentation, but **nothing here has run against a live SAP or Salesforce tenant**.

## Where to look

| If you have | Read |
|---|---|
| 2 minutes | [`src/cashapp/match.py`](src/cashapp/match.py), function `decide`: the whole policy |
| 5 minutes | [Decisions](docs/DECISIONS.md): what was chosen, why, and what would change it |
| 10 minutes | [`sql/04_matching.sql`](sql/04_matching.sql): money safety enforced by the database |
| A client meeting | [Discovery and rollout](docs/DISCOVERY.md), [data model and SAP mapping](docs/DATA_MODEL.md) |

## Not built

Two-person approval, cash-on-account and currency-difference postings to SAP (they are flagged for a manual step), several payments in one batch entry, single sign-on.

---
Space B and all companies, people and bank accounts here are invented. Built with Claude Code as coding partner.
