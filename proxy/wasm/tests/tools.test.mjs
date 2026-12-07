// Le registre des outils de la page (chat/tools/index.js) : les
// DÉCLARATIONS du proxy (/ui/session, `chat.page`) attachées à
// l'EXÉCUTION de la page (install), et le module d'une extension importé
// (installAll). Les déclarations sont écrites ici à la main, à la forme de
// ui/page_tools.py.
import "./setup.mjs";
import { test, vi } from "vitest";
import assert from "node:assert/strict";

const tools = await import("../../llm_proxy/ui/web/static/chat/tools/index.js");
const { setWaker } = await import("../../llm_proxy/ui/web/static/chat/tools/device/notifications.js");

const fn = (name, description) => ({ type: "function", function: { name, description,
  parameters: { type: "object", properties: {} } } });
const page = (families, extra = []) => ({
  families,
  tools: [...families.flatMap((f) => f.tools).map((n) => ({ name: n, spec: fn(n, `déclaré : ${n}`),
                                                            settings: { borne: 3 } })), ...extra],
});

test("install : la déclaration du proxy sur l'exécution de la page, rien sans l'une ou l'autre", () => {
  const errors = tools.install(page([
    { key: "context", label: "Date", hint: "h", on: true, guidance: "", tools: ["device_context", "fantome"] },
    { key: "ask", label: "Questions", fixed: true, guidance: "Consigne figée.", tools: ["ask_user"] },
    { key: "inconnue", label: "?", tools: ["device_context"] },
  ]));
  assert.deepEqual(errors, ["outil « fantome » : déclaré, sans exécution",
                            "famille « inconnue » : déclarée, sans exécution"]);
  assert.deepEqual(tools.FAMILIES.map((f) => f.key), ["context", "ask"]);
  assert.deepEqual(tools.menuFamilies().map((f) => f.key), ["context"], "une famille fixed n'est pas au menu");
  assert.deepEqual(tools.defaultFamilies(), ["context"]);
  const ctx = {};
  assert.deepEqual(tools.specs(ctx, ["context"]).map((s) => s.function.description),
                   ["déclaré : device_context", "déclaré : ask_user"]);
  assert.equal(tools.guidance(ctx, []), "Consigne figée.");
  assert.ok(tools.isTool("device_context") && !tools.isTool("fantome") && !tools.isTool("get_location"),
            "une exécution sans déclaration (get_location) n'est pas un outil de la page");
});

test("installAll : le module d'une extension rend son exécution ; hors déclaration, écarté", async () => {
  const declared = page([], [{ name: "vibrer", spec: fn("vibrer", "Fait vibrer."), settings: { max_ms: 500 },
                               module: "/ui/extensions/vib/vib.js?v=1" },
                             { name: "flou", spec: fn("flou", "x"), module: "/ui/extensions/flou/flou.js?v=1" }]);
  declared.families = [{ key: "vib", label: "Vibreur", tools: ["vibrer"] },
                       { key: "flou", label: "Flou", tools: ["flou"] }];
  const modules = {
    "/ui/extensions/vib/vib.js?v=1": { default: (ext) => ({ tools: [new (class extends ext.PageTool {
      constructor() { super({ name: "vibrer" }); }
      /** @override */
      run() { return `vibré ${this.settings.max_ms} ms`; }
    })()] }) },
    // Une exécution d'un autre nom que celui que l'extension déclare.
    "/ui/extensions/flou/flou.js?v=1": { default: (ext) => ({ tools: [new (class extends ext.PageTool {
      constructor() { super({ name: "autre" }); }
      /** @override */
      run() { return "x"; }
    })()] }) },
  };
  const errors = await tools.installAll(declared, async (url) => modules[url]);
  assert.ok(errors.some((e) => e.includes("« flou » : sans exécution")), errors.join("; "));
  assert.deepEqual(tools.FAMILIES.map((f) => f.key), ["vib"]);
  assert.deepEqual((await tools.run("vibrer", "{}", {})).result, "vibré 500 ms");
  assert.equal(tools.specs({}, ["vib"])[0].function.description, "Fait vibrer.");
  const failed = await tools.installAll(declared, async () => { throw new Error("réseau"); });
  assert.ok(failed.some((e) => e.includes("réseau")) && !tools.isTool("vibrer"));
});

test("une carte d'un outil non installé s'affiche encore, mais ses boutons ne font rien", async () => {
  tools.install(page([{ key: "context", label: "Date", tools: ["device_context"] }]));
  assert.ok(!tools.isTool("speak"), "speak n'est pas déclaré : refusé par l'admin");
  const kept = { id: "k", name: "speak", text: "bonjour" };
  assert.equal(tools.keptView(kept).title, "Lu à voix haute", "l'exécution connue rend toujours la carte");
  assert.equal(await tools.keptAct(kept, "say", {}), "Outil indisponible sur ce proxy.");
  assert.equal(tools.keptView({ id: "k", name: "inconnu" }).title, "Outil indisponible sur ce proxy");
  assert.equal(tools.placement({ name: "ask_user" }), "sheet", "l'exécution reste connue");
  assert.equal(tools.view({ name: "inconnu" }).actions.length, 0);
  await assert.rejects(tools.act({ name: "ask_user" }, "x", {}), /indisponible/);
});

test("installAll : une famille non déclarée, ou une installation dépassée, n'installe rien", async () => {
  const declared = { families: [{ key: "vib", label: "Vibreur", tools: ["vibrer2"] }],
    tools: [{ name: "vibrer2", spec: fn("vibrer2", "x"), module: "/m.js" }] };
  const mod = (key) => ({ default: (ext) => {
    const t = new (class extends ext.PageTool { constructor() { super({ name: "vibrer2" }); } run() { return "ok"; } })();
    return { tools: [t], families: [{ key, tools: [t] }] };
  } });
  const errors = await tools.installAll(declared, async () => mod("autre"));
  assert.ok(errors.some((e) => e.includes("« autre » : non déclarée")) && !tools.isTool("vibrer2"));
  let release;
  const slow = tools.installAll(declared, () => new Promise((r) => { release = () => r(mod("vib")); }));
  await tools.installAll({ families: [], tools: [] }, async () => null);   // une session plus récente
  release();
  assert.ok((await slow).includes("installation dépassée par une plus récente"));
  assert.ok(!tools.isTool("vibrer2"));
});

// ── wakeup ──────────────────────────────────────────────────────────

const woken = [];
const conv = (id, chain = 0) => ({ id, messages: [{ role: "user", content: "x", ...(chain ? { wakeup: { chain } } : {}) }] });
const wake = (args, c, live = {}) => tools.run("wakeup", JSON.stringify({ reason: "r", prompt: "vérifie le build", ...args }),
                                               { conv: c, live });

/** Le test, l'outil wakeup installé (max_delay 60, max_chain 2), l'horloge simulée. */
function withWakeup(name, body) {
  test(name, async () => {
    tools.install({ families: [{ key: "wakeup", label: "Réveil", tools: ["wakeup"] }],
                    tools: [{ name: "wakeup", spec: fn("wakeup", "x"), settings: { max_delay: 60, max_chain: 2 } }] });
    woken.length = 0;
    setWaker(async (k) => { woken.push([k.conv, k.prompt]); return true; });
    vi.useFakeTimers();
    try { await body(); } finally { vi.useRealTimers(); }
  });
}

withWakeup("wakeup : la consigne revient à sa conversation à l'heure dite, en comptant les réveils d'affilée", async () => {
  const live = {};
  assert.doesNotMatch((await wake({ delay_minutes: 5 }, conv("c1", 1), live)).result, /^Error/);
  assert.equal(live.kept[0].chain, 2);
  vi.advanceTimersByTime(5 * 60_000 - 1);
  assert.deepEqual(woken, []);
  vi.advanceTimersByTime(1);
  assert.deepEqual(woken, [["c1", "vérifie le build"]]);
});

withWakeup("wakeup : délai, consigne et réveils d'affilée bornés", async () => {
  for (const [args, c, cas] of [[{ delay_minutes: 0 }, conv("c2"), "délai nul"],
                                [{ delay_minutes: 61 }, conv("c2"), "au-delà de max_delay"],
                                [{ delay_minutes: 5, prompt: " " }, conv("c2"), "consigne vide"],
                                [{ delay_minutes: 5 }, conv("c2", 2), "max_chain réveils d'affilée"]]) {
    assert.match((await wake(args, c)).result, /^Error: /, cas);
  }
  vi.advanceTimersByTime(61 * 60_000);
  assert.deepEqual(woken, []);
});

withWakeup("wakeup : un seul réveil armé par conversation, le dernier", async () => {
  const c = conv("c4"), live = {};
  await wake({ delay_minutes: 5, prompt: "premier" }, c, live);
  assert.match((await wake({ delay_minutes: 10, prompt: "second" }, c, live)).result, /replaces/);
  assert.equal(live.kept[0].cancelled, true, "la carte du premier dit qu'il est annulé");
  vi.advanceTimersByTime(10 * 60_000);
  assert.deepEqual(woken, [["c4", "second"]]);
});

withWakeup("wakeup : supprimer la conversation annule son réveil", async () => {
  await wake({ delay_minutes: 1 }, conv("c3"));
  tools.forget("c3");
  vi.advanceTimersByTime(60_000);
  assert.deepEqual(woken, []);
});

// ── les fichiers produits par un bac (sandbox/files.js) ─────────────────

test("deliver : un fichier binaire part au proxy et se télécharge ; en incognito il reste dans l'onglet", async () => {
  const { deliver } = await import("../../llm_proxy/ui/web/static/chat/tools/sandbox/files.js");
  const zip = new Uint8Array([0x50, 0x4b, 3, 4, 0, 0, 7]);
  const posted = [];
  const real = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    if (init && init.method === "POST") {
      const body = JSON.parse(init.body);
      posted.push(body);
      if (body.name === "trop.zip") {
        return { ok: false, status: 413, json: async () => ({ error: { message: "fichier trop grand" } }) };
      }
      return { ok: true, status: 200, json: async () => ({ url: "/ui/assets/a1" }) };
    }
    assert.equal(url, "/ui/assets/a1");
    return { ok: true, arrayBuffer: async () => zip.buffer };
  };
  try {
    const live = {};
    const conv = { id: "c1" };
    const { lines } = await deliver({ live, conv }, [
      { name: "out/projet.zip", bytes: zip },
      { name: "main.dart", bytes: new TextEncoder().encode("void main() {}") },
      { name: "trop.zip", bytes: zip },
      { name: "simple.pdf", bytes: new TextEncoder().encode("%PDF-1.4\n1 0 obj\n") },
    ]);
    assert.match(lines[0], /^Fichier « projet\.zip » \(7 o\) proposé au téléchargement/);
    assert.match(lines[2], /^Error: « trop\.zip » non gardé : fichier trop grand/);
    assert.deepEqual(posted.map((b) => b.name), ["projet.zip", "trop.zip", "simple.pdf"],
                     "un texte lisible ne part pas au proxy ; un PDF lisible, si");
    assert.equal(posted[0].produced, true);
    assert.equal(posted[0].conversation, "c1");
    const sent = Uint8Array.from(atob(posted[0].data.split(",")[1]), (ch) => ch.charCodeAt(0));
    assert.deepEqual([...sent], [...zip]);
    assert.deepEqual(live.files.map((f) => [f.name, f.url || null, f.content || null]),
                     [["projet.zip", "/ui/assets/a1", null], ["main.dart", null, "void main() {}"],
                      ["simple.pdf", "/ui/assets/a1", null]]);
    assert.deepEqual([...await tools.fileContent(live.files[0])], [...zip]);

    const hidden = {};
    posted.length = 0;
    await deliver({ live: hidden, conv: { id: "c2", incognito: true } }, [{ name: "a.zip", bytes: zip }]);
    assert.equal(posted.length, 0, "incognito : rien ne part au proxy");
    assert.equal(hidden.files[0].url, undefined);
    assert.deepEqual([...await tools.fileContent(hidden.files[0])], [...zip]);
  } finally {
    globalThis.fetch = real;
  }
});
