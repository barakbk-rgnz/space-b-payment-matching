sap.ui.define(["./Base"], (Base) => {
  "use strict";
  return Base.extend("spaceb.payments.controller.List", {
    onInit() { this.onRoute("list", (a) => { this.query = a["?query"] || {}; return this.load(); }); },
    async load() {
      const q = this.query, p = new URLSearchParams();
      for (const [ui, name] of [["flag", "flag"], ["month", "month"], ["by", "matched_by"], ["reason", "reason"], ["sap", "sap"], ["q", "q"]]) { if (q[ui]) { p.set(name, q[ui]); } }
      const d = await this.api.get("/payments?" + p);
      const title = { red: "Payments to check", green: "Payments matched", closed: "Not customer payments" }[q.flag] || "Payments";
      const parts = [q.reason, q.by && this.format.how(q.by), q.sap && this.format.sapText(q.sap), q.month].filter(Boolean);
      this.model({ ...d, title, filter: parts.join(", "), flag: q.flag || "all", q: q.q || "", shown: d.payments.length });
    },
    onSearch(e) { this.toList({ ...this.query, q: e.getParameter("query") || undefined }); },
    onFlag(e) { const f = e.getParameter("item").getKey(); const { month, q } = this.query; this.toList({ ...(f === "all" ? {} : { flag: f }), ...(month ? { month } : {}), ...(q ? { q } : {}) }); },
    onOpen(e) { this.router().navTo("payment", { id: e.getSource().getBindingContext().getProperty("line_id") }); }
  });
});
