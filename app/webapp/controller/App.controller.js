sap.ui.define(["sap/ui/core/mvc/Controller"], (Controller) => { "use strict"; return Controller.extend("spaceb.payments.controller.App", {
  onHome() { this.getOwnerComponent().getRouter().navTo("home"); }
}); });
