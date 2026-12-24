sap.ui.define(["sap/ui/core/format/NumberFormat"], (NumberFormat) => {
  "use strict";
  const nf = NumberFormat.getFloatInstance({ minFractionDigits: 2, maxFractionDigits: 2 });
  const short = NumberFormat.getFloatInstance({ style: "short", maxFractionDigits: 1 });
  const HOW = { ID: "By ID", ACCOUNT: "By account name", MEMORY: "From memory", PERSON: "By accountant" };
  const SAP = { PENDING: ["Waiting to send", "Information"], SENT: ["Sent, not booked yet", "Information"], BOOKED: ["Booked in SAP", "Success"], REJECTED: ["Rejected", "Error"], HELD: ["Manual step in SAP", "Warning"], CANCELLED: ["Cancelled", "None"] };
  return {
    money: (v) => v === null || v === undefined ? "" : nf.format(v / 100),
    amounts: (o) => Object.entries(o || {}).sort((a, b) => b[1] - a[1]).map(([c, v]) => short.format(v / 100) + " " + c).join(" · "),
    flagText: (f) => ({ green: "Matched", red: "To check", closed: "Not a customer" })[f] || "",
    flagState: (f) => ({ green: "Success", red: "Error" })[f] || "None",
    flagIcon: (f) => ({ green: "sap-icon://flag", red: "sap-icon://flag", closed: "sap-icon://decline" })[f],
    how: (h) => HOW[h] || "",
    sapText: (s) => SAP[s] ? SAP[s][0] : "",
    sapState: (s) => SAP[s] ? SAP[s][1] : "None",
    writeoff: (r) => ({ CASH_DISCOUNT: "cash discount", BANK_FEE: "bank charge" })[r] || "",
    action: (a) => ({ AUTO_MATCH: "Matched automatically", QUEUED: "Flagged red", CONFIRM: "Confirmed", REVERSE: "Reversed", NOT_CUSTOMER: "Marked as not a customer" })[a] || a,
    list: (a) => (a || []).join(", ")
  };
});
