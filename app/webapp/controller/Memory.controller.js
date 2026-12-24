sap.ui.define(["./Base", "sap/m/MessageBox"], (Base, MessageBox) => {
  "use strict";
  return Base.extend("spaceb.payments.controller.Memory", {
    onInit() { this.onRoute("memory", this.load); },
    async load() { this.model({ rows: await this.api.get("/memory") }); },
    onSource(e) { this.router().navTo("payment", { id: e.getSource().getBindingContext().getProperty("learned_from") }); },
    onForget(e) {
      const r = e.getSource().getBindingContext().getObject();
      MessageBox.confirm("Forget that " + r.payer_name + " pays for " + r.customer_name + "? Past matches stay as they are.", { onClose: (a) => { if (a === "OK") {
        this.safely(async () => { await this.api.post("/memory/forget", { iban: r.iban, customer: r.customer }); await this.load(); });
      } } });
    }
  });
});
