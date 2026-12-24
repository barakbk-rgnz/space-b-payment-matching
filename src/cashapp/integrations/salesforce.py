"""Salesforce REST API: OAuth client credentials, SOQL, cursor paging.

Custom fields (ending in __c) are named in FIELDS, the only place a different org needs edits.
"""
from __future__ import annotations

from collections.abc import Iterator

import httpx

from .http import Api, IntegrationError
from .sap import cents

FIELDS = {"erp_number": "ERP_Customer_Number__c", "vat": "VAT_ID__c", "role": "Role__c", "material": "SAP_Material__c"}


class Salesforce:
    def __init__(self, base_url: str, client_id: str, client_secret: str, client: httpx.Client | None = None, version: str = "v67.0", **kw):
        self.client = client or httpx.Client(timeout=httpx.Timeout(20, connect=5))
        self.base, self.version = base_url.rstrip("/"), version
        self._id, self._secret, self._token = client_id, client_secret, None
        self.login = Api("Salesforce login", self.base, self.client, **kw)
        self.api = Api("Salesforce", self.base, self.client, auth=self._auth, **kw)

    def _auth(self, renew: bool) -> dict:
        if renew or not self._token:
            r = self.login.send("POST", "/services/oauth2/token",
                                data={"grant_type": "client_credentials", "client_id": self._id, "client_secret": self._secret})
            self._token = r.json().get("access_token")
            if not self._token:
                raise IntegrationError("Salesforce login returned no token")
        return {"Authorization": f"Bearer {self._token}"}

    def query(self, soql: str) -> Iterator[dict]:
        d = self.api.send("GET", f"/services/data/{self.version}/query", params={"q": soql}).json()
        seen = 0
        while True:
            seen += len(d["records"])
            yield from d["records"]
            if d["done"]:
                break
            d = self.api.send("GET", d["nextRecordsUrl"]).json()
        if seen != d["totalSize"]:
            raise IntegrationError(f"Salesforce: expected {d['totalSize']} records, received {seen}")

    def extract(self) -> dict[str, tuple[list[str], list[tuple]]]:
        f = FIELDS
        return {
            "crm_account": (["id", "name", "tradestyle", "parent_id", "billing_country", "vat_id", "erp_customer_number"],
                            [(r["Id"], r["Name"], r["Tradestyle"], r["ParentId"], r["BillingCountryCode"], r[f["vat"]], r[f["erp_number"]])
                             for r in self.query(f"SELECT Id, Name, Tradestyle, ParentId, BillingCountryCode, {f['vat']}, {f['erp_number']} FROM Account ORDER BY Id")]),
            "crm_contact": (["id", "account_id", "name", "email", "role"],
                            [(r["Id"], r["AccountId"], r["Name"], r["Email"], r[f["role"]])
                             for r in self.query(f"SELECT Id, AccountId, Name, Email, {f['role']} FROM Contact ORDER BY Id")]),
            "crm_product": (["id", "product_code", "name", "sap_material"],
                            [(r["Id"], r["ProductCode"], r["Name"], r[f["material"]]) for r in self.query(f"SELECT Id, ProductCode, Name, {f['material']} FROM Product2 ORDER BY Id")]),
            "crm_order": (["id", "order_number", "account_id", "po_number", "effective_date", "total_amount", "currency"],
                          [(r["Id"], r["OrderNumber"], r["AccountId"], r["PoNumber"], r["EffectiveDate"], cents(str(r["TotalAmount"])), r["CurrencyIsoCode"])
                           for r in self.query("SELECT Id, OrderNumber, AccountId, PoNumber, EffectiveDate, TotalAmount, CurrencyIsoCode FROM Order ORDER BY Id")]),
            "crm_order_item": (["order_id", "line", "product_id", "quantity", "amount"],
                               [(r["OrderId"], int(r["OrderItemNumber"]), r["Product2Id"], int(r["Quantity"]), cents(str(r["TotalPrice"])))
                                for r in self.query("SELECT OrderId, OrderItemNumber, Product2Id, Quantity, TotalPrice FROM OrderItem ORDER BY OrderId, OrderItemNumber")]),
        }
