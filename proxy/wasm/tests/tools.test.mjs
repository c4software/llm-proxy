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
const { activity } = await import("../../llm_proxy/ui/web/static/chat/tools/device/screenshare.js");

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

// ── guidage à l'écran (device/guide.js) ─────────────────────────────────
// Le navigateur doublé à sa frontière : le sélecteur (getDisplayMedia) rend
// un flux de 2560×1440 dont les pistes s'arrêtent et préviennent (ended) ;
// la vidéo et le canevas où l'image est prise.

const screen = { tracks: [] };

/** Le test, la famille installée (max_side 1280), le navigateur doublé. */
function withScreen(name, body) {
  test(name, async () => {
    tools.install({ families: [{ key: "screen_guide", label: "Guidage", tools: ["screen_look", "screen_guide"] }],
                    tools: ["screen_look", "screen_guide"].map((n) => ({ name: n, spec: fn(n, "x"),
                                                                         settings: { max_side: 1280 } })) });
    const saved = { media: navigator.mediaDevices, create: document.createElement };
    screen.tracks = [];
    navigator.mediaDevices = { getDisplayMedia: async () => {
      const track = { stopped: false, on: {}, stop() { this.stopped = true; },
                      addEventListener(t, f) { this.on[t] = f; }, removeEventListener() {} };
      screen.tracks.push(track);
      return { getTracks: () => [track] };
    } };
    document.createElement = (tag) => (tag === "video"
      ? { videoWidth: 2560, videoHeight: 1440, play: async () => {}, addEventListener() {} }
      : { getContext: () => ({ drawImage() {} }), toDataURL: () => "data:image/jpeg;base64,AA" });
    try { await body(); } finally {
      tools.forget("g1");
      tools.forget("g2");
      navigator.mediaDevices = saved.media;
      document.createElement = saved.create;
    }
  });
}

const ctxOf = (id) => ({ conv: { id } });
/** La carte de screen_look répondue par « Partager l'écran ». @param {string} id */
async function share(id) {
  const w = { id: "call", ...(await tools.prepare("screen_look", JSON.stringify({ reason: "voir" }), ctxOf(id))) };
  return tools.act(w, "share", ctxOf(id));
}
/** La carte d'une étape, ou {error}. @param {string} id @param {object} args */
const step = async (id, args) => {
  const card = await tools.prepare("screen_guide", JSON.stringify({ instruction: "Cliquez ici", ...args }), ctxOf(id));
  return card.error ? card : { id: "step", ...card };
};

withScreen("guidage : le partage reste ouvert pour sa conversation, les images suivantes partent sans carte", async () => {
  assert.equal(tools.waits("screen_look", {}, ctxOf("g1")), true, "le premier regard demande le partage");
  const first = await share("g1");
  assert.equal(first.image, "data:image/jpeg;base64,AA");
  assert.match(first.result, /1280×720/, "les dimensions de l'image réduite à max_side");
  assert.equal(tools.waits("screen_look", {}, ctxOf("g1")), false);
  assert.match((await tools.run("screen_look", "{}", ctxOf("g1"))).result, /1280×720/);
  assert.equal(screen.tracks.length, 1, "pas de nouvelle demande au navigateur");
  assert.equal(tools.waits("screen_look", {}, ctxOf("g2")), true, "une autre conversation ne voit pas ce partage");
  assert.match((await step("g2", {})).error, /^Error: /);
});

withScreen("screen_guide : la zone visée est rognée à l'image, ignorée si incomplète, vide ou hors de l'image", async () => {
  await share("g1");
  for (const [args, want, cas] of [
    [{ x: 640, y: 360, width: 128, height: 72 }, { left: 0.5, top: 0.5, width: 0.1, height: 0.1 }, "dans l'image"],
    [{ x: 1216, y: -36, width: 128, height: 72 }, { left: 0.95, top: 0, width: 0.05, height: 0.05 }, "rognée"],
    [{ x: 640, y: 360 }, null, "sans taille"],
    [{ x: null, y: 360, width: 10, height: 10 }, null, "x nul"],
    [{ x: "640", y: 360, width: 10, height: 10 }, null, "x en texte"],
    [{ x: 640, y: 360, width: 0, height: 10 }, null, "largeur nulle"],
    [{ x: 1300, y: 10, width: 10, height: 10 }, null, "à droite de l'image"],
    [{ x: -100, y: 10, width: 50, height: 10 }, null, "à gauche de l'image"],
  ]) {
    assert.deepEqual((await step("g1", args)).area, want, cas);
  }
});

withScreen("guidage : Fait rend la nouvelle image ; Je bloque transmet le commentaire", async () => {
  await share("g1");
  const done = await tools.act(await step("g1", {}), "done", ctxOf("g1"));
  assert.match(done.result, /fait l'étape/);
  assert.equal(done.image, "data:image/jpeg;base64,AA");
  const stuck = await step("g1", {});
  stuck.comment = "le bouton est grisé";
  const got = await tools.act(stuck, "stuck", ctxOf("g1"));
  assert.match(got.result, /bloqué.*le bouton est grisé/);
  assert.ok(got.image);
});

withScreen("guidage : Arrêter, le bouton du navigateur ou la suppression de la conversation coupent le partage", async () => {
  const ways = {
    "Arrêter": async () => tools.act(await step("g1", {}), "stop", ctxOf("g1")),
    "bouton du navigateur": async () => screen.tracks.at(-1).on.ended(),
    "conversation supprimée": async () => tools.forget("g1"),
  };
  for (const [cas, cut] of Object.entries(ways)) {
    await share("g1");
    await cut();
    assert.equal(screen.tracks.at(-1).stopped, true, cas);
    assert.equal(tools.waits("screen_look", {}, ctxOf("g1")), true, cas);
    assert.match((await step("g1", {})).error, /^Error: /, cas);
  }
});

withScreen("guidage : une étape répondue après la fin du partage le dit, sans image", async () => {
  await share("g1");
  const w = await step("g1", {});
  screen.tracks.at(-1).on.ended();
  const got = await tools.act(w, "done", ctxOf("g1"));
  assert.match(got.result, /partage d'écran est arrêté/);
  assert.equal(got.image, undefined);
});

withScreen("guidage : entre deux étapes, la fenêtre suit la réponse depuis l'étape faite, puis sa fin", async () => {
  const m = { id: "a1", role: "assistant", content: "Avant. ", reasoning: "Pensée d'avant. ", tools: [] };
  const conv = { id: "g1", messages: [{ role: "user", content: "aide-moi" }, m] };
  let running = false;
  const ctx = { conv, live: m, running: () => running };
  await tools.act({ id: "call", name: "screen_look", args: {} }, "share", ctx);
  running = true;
  await tools.act(await step("g1", {}), "done", ctx);
  assert.deepEqual(activity("reasoning"), { label: "Le modèle réfléchit…", text: "", busy: true,
                                            last: "Cliquez ici", stuck: false }, "rien d'écrit depuis l'étape");
  m.reasoning += "Le menu est ouvert.";
  assert.equal(activity("reasoning").text, "Le menu est ouvert.", "la réflexion depuis l'étape seulement");
  m.tools.push({ id: "t", name: "screen_look", status: "running" });
  assert.equal(activity("reasoning").label, "Le modèle regarde l'écran…");
  m.tools[0].status = "done";
  m.content += "Voilà, c'est réglé.";
  assert.equal(activity("content").text, "Voilà, c'est réglé.");
  running = false;
  m.final = "Voilà, c'est réglé.";
  assert.deepEqual(activity("content"), { label: "Le modèle a terminé.", text: "Voilà, c'est réglé.", busy: false,
                                          last: "Cliquez ici", stuck: false }, "fini : la réponse du dernier tour");
  // Un nouveau message : sa réponse se suit depuis son début, sans l'étape d'avant.
  running = true;
  conv.messages.push({ role: "user", content: "et ensuite ?" },
                     { id: "a2", role: "assistant", content: "", reasoning: "Je regarde.", tools: [] });
  assert.deepEqual(activity("reasoning"), { label: "Le modèle réfléchit…", text: "Je regarde.", busy: true,
                                            last: "", stuck: false });
});

withScreen("guidage : la fin d'une réponse est dite telle qu'elle est (bloqué, carte, interruption, rien de neuf)", async () => {
  const m = { id: "a1", role: "assistant", content: "Avant.", reasoning: "", tools: [] };
  const ctx = { conv: { id: "g1", messages: [m] }, live: m, running: () => false };
  await tools.act({ id: "call", name: "screen_look", args: {} }, "share", ctx);
  await tools.act(await step("g1", {}), "stuck", ctx);
  for (const [fin, label, text, cas] of [
    [{ waiting: { id: "q" } }, "Le modèle attend votre réponse dans le chat.", "", "une carte l'attend"],
    [{ error: "Connexion interrompue : x" }, "La réponse s'est interrompue.", "Connexion interrompue : x", "erreur"],
    [{ cut: "stream" }, "La réponse s'est interrompue.", "", "flux coupé"],
    [{ final: "" }, "Le modèle a terminé.", "", "dernier tour sans texte : pas le texte d'avant"],
  ]) {
    Object.assign(m, { waiting: null, error: "", cut: "", final: undefined }, fin);
    assert.deepEqual(activity("content"), { label, text, busy: false, last: "Cliquez ici", stuck: true }, cas);
  }
});

// ── les fichiers donnés à un bac, et ceux qu'il produit (sandbox/files.js) ──

test("inputs : toute pièce jointe arrive au bac, octets intacts, qu'elle soit dans la page ou chez le proxy", async () => {
  const { inputs } = await import("../../llm_proxy/ui/web/static/chat/tools/sandbox/files.js");
  const real = globalThis.fetch;
  const asked = [];
  globalThis.fetch = async (url) => {
    asked.push(url);
    return url === "/ui/assets/a1" ? { ok: true, status: 200, blob: async () => new Blob([new Uint8Array([9, 0, 255])]) }
      : { ok: false, status: 404 };
  };
  const conv = { id: "c1", messages: [
    { role: "user", attachments: [{ kind: "file", name: "a.xlsx", data: "data:application/octet-stream;base64,AAA=" },
                                  { kind: "text", name: "n.txt", data: "é" }, { kind: "text", name: "vide.txt", data: "" }] },
    { role: "user", attachments: [{ kind: "file", name: "a.xlsx", data: "data:application/octet-stream;base64,UEsA/w==" },
                                  { kind: "file", name: "garde.pdf", data: "/ui/assets/a1" },
                                  { kind: "file", name: "efface.pdf", data: "/ui/assets/a2" },
                                  { kind: "image", name: "ailleurs.png", data: "https://exemple.fr/x.png" },
                                  { kind: "text", name: 'ventes "T1".csv', data: "1" },
                                  { kind: "text", name: "e\u0301te\u0301.csv", data: "2" },
                                  { kind: "image", name: "p.png", data: "data:image/png;base64,iVBO" }] }] };
  try {
    const got = await inputs({ conv }, ["a.xlsx", "n.txt", "vide.txt", "garde.pdf", "p.png"]);
    assert.deepEqual(got.map((f) => [f.name, [...f.bytes]]), [
      ["a.xlsx", [0x50, 0x4b, 0, 255]], ["n.txt", [0xc3, 0xa9]], ["vide.txt", []], ["garde.pdf", [9, 0, 255]],
      ["p.png", [0x89, 0x50, 0x4e]]], "la plus récente de ce nom");
    // Le nom tel que le modèle le lit dans son message (« " » → « ' »), et accents composés.
    const named = await inputs({ conv }, ["ventes 'T1'.csv", "\u00e9t\u00e9.csv"]);
    assert.deepEqual(named.map((f) => String.fromCharCode(...f.bytes)), ["1", "2"]);
    for (const name of ["efface.pdf", "absent.pdf", "ailleurs.png"]) {
      await assert.rejects(inputs({ conv }, [name]), new RegExp(`^Error: fichier « ${name} » : `), name);
    }
    assert.ok(asked.every((u) => u.startsWith("/ui/assets/")), "aucune requête vers un autre site");
  } finally {
    globalThis.fetch = real;
  }
});

test("run_sql refuse un classeur au lieu d'en faire une table illisible", async () => {
  const { tabular } = await import("../../llm_proxy/ui/web/static/chat/tools/sandbox/tables.js");
  assert.throws(() => tabular("ventes.xlsx", new Uint8Array([0x50, 0x4b, 3, 4, 0, 10, 65, 10])), /pas un fichier texte/);
  assert.deepEqual(tabular("v.csv", new TextEncoder().encode("a;b\n1;2")).rows, [[1, 2]]);
});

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
