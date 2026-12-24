"""SAP S/4HANA over OData V2.

Service, entity and field names follow SAP's published APIs (API_BUSINESS_PARTNER,
API_OPLACCTGDOCITEMCUBE_SRV, API_BILLING_DOCUMENT_SRV, API_PRODUCT_SRV). Tested
against the simulator in cashapp/mock, not against a live S/4HANA tenant.
"""
from __future__ import annotations

import base64
from collections.abc import Iterator
from datetime import datetime, timezone
from decimal import Decimal

import httpx

from .http import Api, IntegrationError

ROOT = "/sap/opu/odata/sap"


def cents(v: str | None) -> int:
    d = Decimal(v or "0") * 100
    if d != d.to_integral_value():
        raise IntegrationError(f"SAP: amount {v} has more than two decimals")
    return int(d)


def day(v: str) -> str:
    """OData V2 dates look like /Date(1790812800000)/."""
    if not (v or "").startswith("/Date("):
        raise IntegrationError(f"SAP: unexpected date {v!r}")
    ms = v[6:].split(")")[0].split("+")[0]
    return datetime.fromtimestamp(int(ms) / 1000, timezone.utc).date().isoformat()


class Sap:
    def __init__(self, base_url: str, user: str, password: str, client: httpx.Client | None = None, page: int = 500, **kw):
        header = {"Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode(), "Accept": "application/json"}
        self.api, self.page = Api("SAP", base_url, client, auth=lambda renew: header, **kw), page

    def rows(self, service: str, entity: str, select: str, **params) -> Iterator[dict]:
        """Follow server-driven paging (d.__next) and also page ourselves with $top/$skip.

        Always ordered: paging an unordered set can skip or repeat rows.
        """
        path, skip = f"{ROOT}/{service}/{entity}", 0
        q = {"$select": select, "$orderby": select.split(",")[0], "$format": "json", **params}
        while True:
            d = self.api.send("GET", path, params={**q, "$top": self.page, "$skip": skip}).json()["d"]
            got = len(d["results"])
            yield from d["results"]
            while d.get("__next"):
                d = self.api.send("GET", d["__next"]).json()["d"]
                got += len(d["results"])
                yield from d["results"]
            if got < self.page:
                return
            skip += got

    def extract(self) -> dict[str, tuple[list[str], list[tuple]]]:
        """Everything cash application needs, shaped as our erp_ tables."""
        bp, items, bill, prod = "API_BUSINESS_PARTNER", "API_OPLACCTGDOCITEMCUBE_SRV", "API_BILLING_DOCUMENT_SRV", "API_PRODUCT_SRV"
        address = {r["BusinessPartner"]: r for r in self.rows(bp, "A_BusinessPartnerAddress", "BusinessPartner,CityName,Country")}
        customers = list(self.rows(bp, "A_Customer", "Customer,CustomerName,VATRegistration"))
        key = "CompanyCode,AccountingDocument,FiscalYear,AccountingDocumentItem"
        open_items = []
        for r in self.rows(items, "A_OperationalAcctgDocItemCube",
                           key + ",Customer,AccountingDocumentType,DebitCreditCode,DocumentDate,PostingDate,TransactionCurrency,AmountInTransactionCurrency,"
                           "DocumentReferenceID,DueCalculationBaseDate,CashDiscount1Days,CashDiscount1Percent,NetPaymentDays",
                           **{"$filter": "FinancialAccountType eq 'D' and ClearingDate eq null", "$orderby": key}):
            open_items.append((r["CompanyCode"], r["AccountingDocument"], int(r["FiscalYear"]), int(r["AccountingDocumentItem"]), r["Customer"],
                               r["AccountingDocumentType"], r["DebitCreditCode"], day(r["DocumentDate"]), day(r["PostingDate"]), r["TransactionCurrency"],
                               abs(cents(r["AmountInTransactionCurrency"])), r["DocumentReferenceID"].lstrip("0"), day(r["DueCalculationBaseDate"]),
                               int(Decimal(r["CashDiscount1Days"])), int(Decimal(r["CashDiscount1Percent"]) * 100), int(Decimal(r["NetPaymentDays"]))))
        return {
            "erp_kna1": (["kunnr", "name1", "ort01", "land1", "stceg"],
                         [(c["Customer"], c["CustomerName"], (address.get(c["Customer"]) or {}).get("CityName"),
                           (address.get(c["Customer"]) or {}).get("Country") or "??", c["VATRegistration"] or None) for c in customers]),
            "erp_knb1": (["kunnr", "bukrs", "knrzb"],
                         [(r["Customer"], r["CompanyCode"], r["AlternativePayerAccount"] or None)
                          for r in self.rows(bp, "A_CustomerCompany", "Customer,CompanyCode,AlternativePayerAccount")]),
            "erp_knbk": (["kunnr", "iban", "koinh"],
                         [(r["BusinessPartner"], r["IBAN"] or r["BankAccount"], r["BankAccountHolderName"])
                          for r in self.rows(bp, "A_BusinessPartnerBank", "BusinessPartner,BankIdentification,IBAN,BankAccount,BankAccountHolderName")]),
            "erp_mara": (["matnr", "maktx"],
                         [(r["Product"], r["ProductDescription"]) for r in self.rows(prod, "A_ProductDescription", "Product,Language,ProductDescription", **{"$filter": "Language eq 'EN'"})]),
            "erp_vbrk": (["vbeln", "bukrs", "fkdat", "kunrg", "waerk", "netwr", "mwsbk", "zuonr"],
                         [(r["BillingDocument"].lstrip("0"), r["CompanyCode"], day(r["BillingDocumentDate"]), r["PayerParty"], r["TransactionCurrency"], cents(r["TotalNetAmount"]),
                           cents(r["TaxAmount"]), r["AssignmentReference"] or None)
                          for r in self.rows(bill, "A_BillingDocument", "BillingDocument,CompanyCode,BillingDocumentDate,PayerParty,TransactionCurrency,TotalNetAmount,TaxAmount,AssignmentReference")]),
            "erp_vbrp": (["vbeln", "posnr", "matnr", "fkimg", "netwr"],
                         [(r["BillingDocument"].lstrip("0"), int(r["BillingDocumentItem"]), r["Material"], int(Decimal(r["BillingQuantity"])), cents(r["NetAmount"]))
                          for r in self.rows(bill, "A_BillingDocumentItem", "BillingDocument,BillingDocumentItem,Material,BillingQuantity,NetAmount", **{"$orderby": "BillingDocument,BillingDocumentItem"})]),
            "erp_bsid": (["bukrs", "belnr", "gjahr", "buzei", "kunnr", "blart", "shkzg", "bldat", "budat", "waers", "wrbtr", "xblnr", "zfbdt", "zbd1t", "zbd1p", "zbd3t"], open_items),
        }
