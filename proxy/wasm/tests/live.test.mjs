// L'onglet En direct (stats/LiveView.vue) : la vitesse des modèles.
import "./setup.mjs";
import { test } from "vitest";
import assert from "node:assert/strict";
import { mount, reply } from "./mount.mjs";
import LiveView from "../../llm_proxy/ui/web/static/stats/LiveView.vue";

document.removeEventListener ??= () => {};

test("Une échelle par mesure, commune aux modèles ; un modèle sans prefill mesuré n'a que la génération", async () => {
  const { panel } = mount(LiveView, { active: true });
  await reply("GET", "/ui/activity", { admin: true, window_seconds: 900, speeds: [
    { model: "a/m", prefill: [null, 2000, null], generation: [null, 25, null] },
    { model: "b/n", generation: [100, 50, null] }] });
  const [m, n] = panel.speeds.value;
  assert.deepEqual(m.charts.map((c) => [c.id, c.last]), [["prefill", 2000], ["generation", 25]]);
  assert.deepEqual(m.charts[1].bars.map((b) => b.height), [0, 25, 0]);
  assert.deepEqual(n.charts.map((c) => [c.id, c.last]), [["generation", 50]]);
  assert.deepEqual(n.charts[0].bars.map((b) => b.ago), [2, 1, 0]);
});
