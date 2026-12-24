// Les tâches longues côté page (chat/useChatTasks.js) : /task lance la
// tâche dans la conversation affichée une fois celle-ci enregistrée ; la
// tâche en cours bloque la page ; à sa fin, son issue s'affiche ; le dossier de
// travail gardé se télécharge ; celui du bac se lit en direct.
import "./setup.mjs";
import { test, vi } from "vitest";
import assert from "node:assert/strict";
import * as Vue from "vue";

const replies = await import("../../llm_proxy/ui/web/static/chat/replies.js");
const { useChatTasks, minutesOf, LIVE_ID } = await import("../../llm_proxy/ui/web/static/chat/useChatTasks.js");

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
            // L'échéance que la route rend, arrondie à la seconde : jusqu'à 0,5 s en avance.
            deadline: Date.now() / 1000 + 20 * 60 + 0.4 };

test("/task lance la tâche après l'enregistrement ; elle bloque jusqu'à son issue", async () => {
  let list = [];
  const order = [];
  const f = stubFetch((method, url) => {
    if (method === "POST" && url === "/ui/tasks") { order.push("post"); list = [T]; return json(T, 201); }
    if (method === "POST") { list = [{ ...T, status: "stopped", error: "arrêtée par l'utilisateur" }]; return json(list[0]); }
    return json({ tasks: list, max_minutes: 240, max_running: 1 });
  });
  try {
    const current = Vue.ref({ id: "c1", model: "essai/m", messages: [] });
    const t = useChatTasks({ current, enabled: true,
                             save: async () => { order.push("persist"); },
                             onUnauthorized: () => order.push("401") });
    await t.load();
    for (const bad of ["/task", "/task 10", "/task dix minutes", "/task 0 x", "/task 2h75 x"]) {
      replies.say("c1", "");
      assert.equal(await t.command(bad), true, bad);
      assert.match(replies.said("c1"), /à 4 h 00/, `${bad} : l'usage, avec la borne du proxy`);
    }
    assert.ok(!f.asked.some(([m]) => m === "POST"), "rien de lancé");
    assert.equal(await t.command("/compact"), false);
    assert.equal(await t.command("/task 20 Fais f()."), true);
    assert.deepEqual(f.asked.at(-1), ["POST", "/ui/tasks",
      { conversation: "c1", prompt: "Fais f().", minutes: 20, model: "essai/m" }]);
    assert.deepEqual(order, ["persist", "post"], "la conversation enregistrée d'abord");
    assert.equal(current.value.title, "Fais f().", "neuve, elle prend le début de la consigne");
    assert.equal(t.running.value.id, "t1");
    assert.equal(t.left.value, "20 min", "arrondi à la minute supérieure");
    current.value = { id: "c2", messages: [] };
    assert.equal(t.running.value, null, "une autre conversation reste libre");
    current.value = { id: "c1", messages: [] };
    const stopping = t.stop();
    current.value = { id: "c2", messages: [] };      // une autre s'affiche pendant l'arrêt
    await stopping;
    await t.load();
    assert.equal(replies.said("c2"), "", "l'issue se dit dans la conversation de la tâche");
    current.value = { id: "c1", messages: [] };
    assert.equal(t.running.value, null);
    assert.match(replies.said("c1"), /arrêtée : arrêtée par l'utilisateur/);
  } finally { f.restore(); }
});

test("deux relectures à la fois ne disent l'issue d'une tâche qu'une fois", async () => {
  const held = [];
  const f = stubFetch(() => new Promise((r) => held.push((status) => r(json(
    { tasks: [{ ...T, status, summary: "tout est prêt" }], max_minutes: 240, max_running: 1 })))));
  try {
    const t = useChatTasks({ current: Vue.ref({ id: "c1", messages: [] }), enabled: true,
                             save: async () => {}, onUnauthorized: () => {} });
    const loaded = t.load();                         // la première : au montage
    held.splice(0).forEach((answer) => answer("running"));
    await loaded;
    const both = [t.load(), t.load()];
    held[0]("done");
    await both[0];
    assert.match(replies.said("c1"), /finie : tout est prêt/);
    replies.say("c1", "plus récent");
    held[1]("done");
    await both[1];
    assert.equal(replies.said("c1"), "plus récent");
  } finally { f.restore(); replies.say("c1", ""); }
});

test("la durée de /task se lit en minutes ou en heures", () => {
  for (const [text, minutes] of [["90", 90], ["3h", 180], ["2h30", 150], ["2H05", 125], ["1h0", 60]]) {
    assert.equal(minutesOf(text), minutes, text);
  }
  for (const bad of ["", "h", "2h60", "1.5h", "30m", "-5", "2h 30"]) {
    assert.ok(Number.isNaN(minutesOf(bad)), bad);
  }
});

test("en incognito, /task ne lance rien", async () => {
  const f = stubFetch(() => json({ tasks: [], max_minutes: 240, max_running: 1 }));
  try {
    const t = useChatTasks({ current: Vue.ref({ id: "c1", incognito: true, messages: [] }),
                             enabled: true, save: async () => {}, onUnauthorized: () => {} });
    assert.equal(await t.command("/task 5 x"), true);
    assert.ok(!f.asked.some(([m]) => m === "POST"));
    assert.match(replies.said("c1"), /incognito/);
  } finally { f.restore(); }
});

test("le dossier de travail gardé d'une conversation se propose au téléchargement", async () => {
  const f = stubFetch(() => json({ tasks: [], max_minutes: 240, max_running: 1,
                                   workspaces: { c1: { size: 1200, created: 1 } } }));
  try {
    const current = Vue.ref({ id: "c1", messages: [] });
    const t = useChatTasks({ current, enabled: true,
                             save: async () => {}, onUnauthorized: () => {} });
    await t.load();
    assert.deepEqual(t.workspace.value, { size: 1200, url: "/ui/conversations/c1/workspace" });
    current.value = { id: "c2", messages: [] };
    assert.equal(t.workspace.value, null, "une autre conversation n'en a pas");
  } finally { f.restore(); }
});

test("le dossier de travail du bac se lit en direct, relu à l'intervalle du proxy", async () => {
  vi.useFakeTimers();
  let files = [];
  const f = stubFetch((method, url) => (url.endsWith("/workspace/live")
    ? json({ open: files.length > 0, files, skipped: [], refresh: 10 })
    : json({ tasks: [], max_minutes: 240, max_running: 1 })));
  try {
    const current = Vue.ref({ id: "c1", messages: [] });
    const t = useChatTasks({ current, enabled: true,
                             save: async () => {}, onUnauthorized: () => {} });
    await t.showLive();
    const lives = () => f.asked.filter(([, url]) => url === "/ui/conversations/c1/workspace/live").length;
    assert.equal(lives(), 1);
    const shown = () => t.live.value.versions[0].files.map((x) => x.path);
    assert.equal(t.live.value.id, LIVE_ID);
    assert.equal(t.live.value.live, true, "ni débogage ni pont");
    t.live.value.network = true;
    assert.deepEqual(shown(), ["(vide)"], "un projet n'est jamais vide");
    files = [{ path: "src/main.rs", size: 12, content: "fn main() {}" }];
    await vi.advanceTimersByTimeAsync(9000);
    assert.equal(lives(), 1, "pas avant l'intervalle");
    await vi.advanceTimersByTimeAsync(1000);
    assert.equal(lives(), 2);
    assert.deepEqual(t.live.value.versions[0].files, [{ path: "src/main.rs", content: "fn main() {}" }]);
    assert.equal(t.live.value.network, true, "le réseau ouvert reste ouvert");
    current.value = { id: "c2", messages: [] };
    await Vue.nextTick();
    assert.equal(t.live.value, null, "une autre conversation : la vue se ferme");
    await vi.advanceTimersByTimeAsync(30000);
    assert.equal(lives(), 2, "et n'est plus relue");
  } finally { f.restore(); vi.useRealTimers(); }
});
