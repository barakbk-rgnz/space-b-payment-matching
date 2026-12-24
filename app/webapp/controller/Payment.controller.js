sap.ui.define(["./Base", "sap/m/MessageToast", "sap/m/MessageBox", "sap/ui/core/Fragment"], (Base, MessageToast, MessageBox, Fragment) => {
  "use strict";
  return Base.extend("spaceb.payments.controller.Payment", {
    onInit() { this.onRoute("payment", (a) => { this.id = a.id; return this.load(); }); },
    async load() {
      const [p, s] = await Promise.all([this.api.get("/payments/" + encodeURIComponent(this.id)), this.ai === undefined ? this.api.get("/summary") : null]);
      if (s) { this.ai = s.ai; }
      p.aiOn = this.ai;
      p.history.forEach((h) => { h.when = new Date(h.at).toLocaleString("en-GB"); });
      p.proposals.forEach((q) => { q.best = q.rank === 1; q.whyText = q.why.join("\n"); });
      p.live = p.postings.length > 0 && p.flag === "green";
      this.model(p);
      this.byId("page").scrollTo(0);
    },
    async done(work, text) {
      const r = await work;
      await this.load();
      MessageToast.show(typeof text === "function" ? text(r) : text, { duration: 5000 });
      if (this.model().getProperty("/sap").some((m) => ["PENDING", "SENT"].includes(m.status))) { setTimeout(() => this.refreshSap(this.id), 1500); }
    },
    async refreshSap(id) { try { const p = await this.api.get("/payments/" + encodeURIComponent(id)); if (this.id === id) { this.model().setProperty("/sap", p.sap); } } catch (e) { /* the next visit shows it */ } },
    post(rows) {
      return this.safely(() => this.done(this.api.post("/payments/" + this.id + "/confirm", { rows, remember: true }), (r) =>
        "Green flag. " + (r.learned_payer_for.length ? "I will remember this payer. " : "") + (r.also_matched ? r.also_matched + " more payments from the same account matched." : "")));
    },
    onAccept(e) {
      const q = e.getSource().getBindingContext().getObject();
      this.post(q.rows.map(({ item, customer, cash, writeoff, reason }) => ({ item, customer, cash, writeoff, reason })));
    },
    onNotCustomer() {
      MessageBox.confirm("Close this payment as not coming from a customer? It will not be sent to SAP.", { onClose: (a) => { if (a === "OK") {
        this.safely(() => this.done(this.api.post("/payments/" + this.id + "/not-customer"), "Closed. Not a customer payment."));
      } } });
    },
    async onReverse() {
      const [Dialog, Button, TextArea] = await new Promise((r) => sap.ui.require(["sap/m/Dialog", "sap/m/Button", "sap/m/TextArea"], (...x) => r(x)));
      const why = new TextArea({ width: "100%", rows: 3, placeholder: "Why is this match wrong?", maxLength: 300, liveChange: (e) => d.getBeginButton().setEnabled(e.getParameter("value").trim().length > 2) });
      const d = new Dialog({ title: "Undo this match", contentWidth: "24rem", content: why, afterClose: () => d.destroy(),
        beginButton: new Button({ text: "Undo match", type: "Reject", enabled: false, press: () => { const reason = why.getValue(); d.close(); this.safely(() => this.done(this.api.post("/payments/" + this.id + "/reverse", { reason }), "Undone. Back to red, and I forgot what I learned from it.")); } }),
        endButton: new Button({ text: "Cancel", press: () => d.close() }) });
      d.addStyleClass("sapUiContentPadding").open();
    },
    onAi() { this.safely(async () => { this.model().setProperty("/suggestion", await this.api.post("/payments/" + this.id + "/suggest")); }); },
    onMail() {
      const m = this.model(), s = m.getProperty("/suggestion"), c = m.getProperty("/contact");
      window.location.href = "mailto:" + encodeURIComponent(c ? c.email : "") + "?subject=" + encodeURIComponent(s.email_subject) + "&body=" + encodeURIComponent(s.email_body);
    },
    // ---------------------------------------------- match by hand
    async onManual() {
      this.dialog = this.dialog || await Fragment.load({ id: this.getView().getId(), name: "spaceb.payments.view.Manual", controller: this });
      this.getView().addDependent(this.dialog);
      const m = this.model();
      m.setProperty("/manual", { customers: [], items: [], left: m.getProperty("/amount"), customer: null });
      this.byId("find").setValue("");
      this.dialog.open();
      const first = m.getProperty("/proposals/0");
      if (first) { this.byId("find").setValue(first.rows[0].customer_name); await this.pick(first.customer_id); }
    },
    async onSuggest(e) {
      const q = e.getParameter("suggestValue");
      if (q.length > 1) { try { this.model().setProperty("/manual/customers", await this.api.get("/customers?q=" + encodeURIComponent(q))); } catch (x) { MessageToast.show(x.message); } }
    },
    onPicked(e) { const i = e.getParameter("selectedItem"); if (i) { this.pick(i.getKey()); } },
    async pick(customer) {
      this.byId("items").removeSelections(true);
      const items = await this.api.get("/customers/" + customer + "/open-items?line_id=" + this.id);
      const m = this.model();
      m.setProperty("/manual/customer", customer);
      m.setProperty("/manual/items", items);
      m.setProperty("/manual/left", m.getProperty("/amount"));
    },
    onTick() {
      const picked = this.byId("items").getSelectedContexts().reduce((n, c) => n + c.getProperty("open_amount"), 0);
      this.model().setProperty("/manual/left", this.model().getProperty("/amount") - picked);
    },
    onManualPost() {
      const m = this.model(), rows = [];
      let left = m.getProperty("/amount");
      const picked = this.byId("items").getSelectedContexts().map((c) => c.getObject()).sort((a, b) => a.open_amount - b.open_amount);
      picked.filter((i) => i.open_amount < 0).forEach((i) => { rows.push({ item: i.item_id, cash: i.open_amount }); left -= i.open_amount; });
      for (const i of picked.filter((x) => x.open_amount > 0)) { const take = Math.min(i.open_amount, left); if (take > 0) { rows.push({ item: i.item_id, cash: take }); left -= take; } }
      if (left > 0) { rows.push({ customer: m.getProperty("/manual/customer"), cash: left }); }
      this.dialog.close();
      this.post(rows);
    },
    onManualClose() { this.dialog.close(); }
  });
});
