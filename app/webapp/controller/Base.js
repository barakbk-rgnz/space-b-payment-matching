sap.ui.define(["sap/ui/core/mvc/Controller", "sap/ui/model/json/JSONModel", "sap/m/MessageBox", "../model/api", "../model/format"], (Controller, JSONModel, MessageBox, api, format) => {
  "use strict";
  return Controller.extend("spaceb.payments.controller.Base", {
    format, api,
    router() { return this.getOwnerComponent().getRouter(); },
    model(data) {
      let m = this.getView().getModel();
      if (!m) { m = new JSONModel(); m.setSizeLimit(2000); this.getView().setModel(m); }
      if (data) { m.setData(data); }
      return m;
    },
    onRoute(name, fn) { this.router().getRoute(name).attachPatternMatched((e) => this.safely(() => fn.call(this, e.getParameter("arguments")))); },
    /** Show progress, and show any failure in words. Never fail silently. */
    async safely(fn) {
      const view = this.getView();
      view.setBusyIndicatorDelay(150);
      view.setBusy(true);
      try { return await fn(); } catch (e) { MessageBox.error(e.message || String(e)); } finally { view.setBusy(false); }
    },
    toList(query) { this.router().navTo("list", { "?query": query }); },
    onHome() { this.router().navTo("home"); },
    onBack() { if (history.length > 1) { history.back(); } else { this.onHome(); } }
  });
});
