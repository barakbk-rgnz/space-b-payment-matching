sap.ui.define(["./Base", "sap/m/MessageToast"], (Base, MessageToast) => {
  "use strict";
  const label = (m) => new Date(m + "-01T12:00:00").toLocaleDateString("en", { month: "long", year: "numeric" });
  return Base.extend("spaceb.payments.controller.Home", {
    onInit() { this.month = ""; this.onRoute("home", this.load); },
    async load() {
      const s = await this.api.get("/summary" + (this.month ? "?month=" + this.month : ""));
      const by = (k) => s.green_by[k] || 0;
      s.month = this.month;
      s.periods = [{ key: "", text: "All months" }, ...s.months.map((m) => ({ key: m.month, text: label(m.month) }))];
      s.green = { id: by("ID"), account: by("ACCOUNT"), memory: by("MEMORY"), person: by("PERSON") };
      s.months.forEach((m) => { m.label = label(m.month); m.percent = m.payments ? Math.round(m.automatic / m.payments * 1000) / 10 : 0; });
      s.push = { booked: s.sap.BOOKED || 0, waiting: (s.sap.PENDING || 0) + (s.sap.SENT || 0), held: s.sap.HELD || 0, rejected: s.sap.REJECTED || 0 };
      this.model(s);
    },
    onMonth(e) { this.month = e.getSource().getSelectedKey(); this.safely(() => this.load()); },
    go(query) { this.toList({ ...query, ...(this.month ? { month: this.month } : {}) }); },
    onRed() { this.go({ flag: "red" }); },
    onGreen() { this.go({ flag: "green" }); },
    onHow(e) { this.go({ flag: "green", by: e.getSource().data("by") }); },
    onReason(e) { this.go({ flag: "red", reason: e.getSource().getBindingContext().getProperty("reason") }); },
    onSap(e) { this.go({ sap: e.getSource().data("sap") }); },
    onMemory() { this.router().navTo("memory"); },
    onPush() { this.safely(async () => { const r = await this.api.post("/sap/push"); await this.load(); MessageToast.show(r.booked + " booked in SAP, " + r.retry_later + " still waiting"); }); }
  });
});
