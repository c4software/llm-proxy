// Copier et enregistrer un fichier de la page (web/static/lib/files.js).
import "./setup.mjs";
import { afterEach, test } from "vitest";
import assert from "node:assert/strict";
import * as Vue from "vue";
import { useCopy } from "../../llm_proxy/ui/web/static/lib/files.js";

const { createElement } = document;
afterEach(() => { document.createElement = createElement; delete document.body; delete document.execCommand; });

test("copier marche aussi en HTTP, où le navigateur n'offre pas navigator.clipboard", async () => {
  assert.ok(!("clipboard" in navigator));
  const copied = [];
  let area;
  document.createElement = () => (area = { style: {}, setAttribute() {}, select() {}, remove() {} });
  document.body = { appendChild() {} };
  document.execCommand = (command) => copied.push([command, area.value]);
  const scope = Vue.effectScope();
  const { copied: name, copy } = scope.run(useCopy);
  await copy({ name: "clé", content: "sk-essai" });
  assert.deepEqual(copied, [["copy", "sk-essai"]]);
  assert.equal(name.value, "clé");
  scope.stop();
});
