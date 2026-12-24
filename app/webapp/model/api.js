sap.ui.define(["sap/m/Dialog", "sap/m/Button", "sap/m/Input", "sap/m/Label", "sap/m/Text", "sap/m/VBox", "sap/m/library"], (Dialog, Button, Input, Label, Text, VBox, mLib) => {
  "use strict";
  // The access key lives in this browser tab only and is never put in a URL.
  let key = null, asking = null;
  try { key = sessionStorage.getItem("spaceb.key"); } catch (e) { /* private mode */ }

  function askKey(wrong) {
    asking = asking || new Promise((resolve) => {
      const input = new Input({ type: "Password", width: "100%", valueState: wrong ? "Error" : "None", valueStateText: "That key did not work", submit: () => dialog.getBeginButton().firePress() });
      const dialog = new Dialog({
        title: "Sign in to Space B", contentWidth: "22rem", escapeHandler: (p) => p.reject(),
        content: new VBox({ items: [new Text({ text: "Your name is recorded with every decision you make." }).addStyleClass("sapUiSmallMarginBottom"), new Label({ text: "Access key", labelFor: input }), input] }),
        beginButton: new Button({ text: "Continue", type: mLib.ButtonType.Emphasized, press: () => {
          if (!input.getValue()) { return; }
          key = input.getValue();
          try { sessionStorage.setItem("spaceb.key", key); } catch (e) { /* keep in memory */ }
          dialog.close();
        } }),
        afterClose: () => { dialog.destroy(); asking = null; resolve(); }
      });
      dialog.addStyleClass("sapUiContentPadding").open();
    });
    return asking;
  }

  async function call(path, body) {
    if (!key) { await askKey(false); }
    const r = await fetch("/api" + path, {
      method: body === undefined ? "GET" : "POST",
      headers: { Authorization: "Bearer " + key, ...(body === undefined ? {} : { "Content-Type": "application/json" }) },
      body: body === undefined ? undefined : JSON.stringify(body)
    });
    if (r.status === 401) { key = null; await askKey(true); return call(path, body); }
    const data = await r.json().catch(() => ({}));
    if (!r.ok) { throw new Error(typeof data.detail === "string" ? data.detail : "The server could not do that (" + r.status + ")"); }
    return data;
  }
  return { get: (p) => call(p), post: (p, b) => call(p, b || {}) };
});
