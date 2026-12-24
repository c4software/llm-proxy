// Le fil du chat (chat/ChatThread.vue) : ce que ses boutons demandent.
import "./setup.mjs";
import { test } from "vitest";
import assert from "node:assert/strict";
import ChatThread from "../../llm_proxy/ui/web/static/chat/ChatThread.vue";
import { mount, settle } from "./mount.mjs";

test("« Réessayer avec » ne part qu'au bouton, et le choix ne suit pas dans une autre conversation", async () => {
  const asked = [];
  const { panel, props } = mount(ChatThread, { current: { id: "a", messages: [] }, onRegenerate: (o) => asked.push(o) });
  panel.retry.value = "model:essai/m:q4";            // ↓ au clavier : la liste change, rien ne part
  await settle();
  assert.deepEqual(asked, []);
  panel.retryWith();
  assert.deepEqual([asked, panel.retry.value], [[{ model: "essai/m:q4" }], ""]);
  panel.retry.value = "reasoning:high";
  props.current = { id: "b", messages: [] };
  await settle();
  assert.equal(panel.retry.value, "");
});
