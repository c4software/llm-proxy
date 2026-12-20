// Les tâches longues côté page (chat/useChatTasks.js) : /task lance la
// tâche dans la conversation affichée une fois celle-ci enregistrée ; la
// tâche en cours bloque la page ; à sa fin, son issue s'affiche.
import "./setup.mjs";
import { test } from "vitest";
import assert from "node:assert/strict";
import * as Vue from "vue";

const { useChatTasks } = await import("../../llm_proxy/ui/web/static/chat/useChatTasks.js");

const json = (body, status = 200) => new Response(JSON.stringify(body),
  { status, headers: { "content-type": "application/json" } });

// fetch remplacé : chaque appel noté (méthode, URL, corps) ; `reply` répond.
function stubFetch(reply) {
  const asked = [];
  const real = globalThis.fetch;
  globalThis.fetch = async (url, init = {}) => {
    asked.push([init.method || "GET", url, init.body ? JSON.parse(init.body) : undefined]);
    return reply(init.method || "GET", url);
  };
  return { asked, restore: () => { globalThis.fetch = real; } };
}

const T = { id: "t1", conversation: "c1", prompt: "Fais f().", status: "running",
            deadline: Date.now() / 1000 + 20 * 60 };

test("/task lance la tâche après l'enregistrement ; elle bloque jusqu'à son issue", async () => {
  let list = [];
  const order = [];
  const f = stubFetch((method, url) => {
    if (method === "POST" && url === "/ui/tasks") { order.push("post"); list = [T]; return json(T, 201); }
    if (method === "POST") { list = [{ ...T, status: "stopped", error: "arrêtée par l'utilisateur" }]; return json(list[0]); }
    return json({ tasks: list, max_minutes: 60, max_running: 1 });
  });
  try {
    const current = Vue.ref({ id: "c1", model: "essai/m", messages: [] });
    const status = Vue.ref("");
    const t = useChatTasks({ current, enabled: true, status,
                             save: async () => { order.push("persist"); },
                             onUnauthorized: () => order.push("401") });
    await t.load();
    for (const bad of ["/task", "/task 10", "/task dix minutes"]) {
      status.value = "";
      assert.equal(await t.command(bad), true, bad);
      assert.match(status.value, /1 à 60/, `${bad} : l'usage, avec la borne du proxy`);
    }
    assert.ok(!f.asked.some(([m]) => m === "POST"), "rien de lancé");
    assert.equal(await t.command("/compact"), false);
    assert.equal(await t.command("/task 20 Fais f()."), true);
    assert.deepEqual(f.asked.at(-1), ["POST", "/ui/tasks",
      { conversation: "c1", prompt: "Fais f().", minutes: 20, model: "essai/m" }]);
    assert.deepEqual(order, ["persist", "post"], "la conversation enregistrée d'abord");
    assert.equal(t.running.value.id, "t1");
    assert.ok(t.left.value >= 19 && t.left.value <= 20, String(t.left.value));
    current.value = { id: "c2", messages: [] };
    assert.equal(t.running.value, null, "une autre conversation reste libre");
    current.value = { id: "c1", messages: [] };
    await t.stop();
    assert.equal(t.running.value, null);
    assert.match(status.value, /arrêtée : arrêtée par l'utilisateur/);
  } finally { f.restore(); }
});

test("en incognito, /task ne lance rien", async () => {
  const f = stubFetch(() => json({ tasks: [], max_minutes: 60, max_running: 1 }));
  try {
    const status = Vue.ref("");
    const t = useChatTasks({ current: Vue.ref({ id: "c1", incognito: true, messages: [] }),
                             enabled: true, status, save: async () => {}, onUnauthorized: () => {} });
    assert.equal(await t.command("/task 5 x"), true);
    assert.ok(!f.asked.some(([m]) => m === "POST"));
    assert.match(status.value, /incognito/);
  } finally { f.restore(); }
});
