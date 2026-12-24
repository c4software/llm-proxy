// Le dossier ouvert (web/static/chat/workspace.js) et ce que la VM Linux en
// montre (chat/tools/sandbox/linuxvm.js, linux.js).
import { PAGE_PROMPTS } from "./setup.mjs";
import { afterEach, test, vi } from "vitest";
import assert from "node:assert/strict";
import * as workspace from "../../llm_proxy/ui/web/static/chat/workspace.js";
import * as linux from "../../llm_proxy/ui/web/static/chat/tools/sandbox/linuxvm.js";
import { install } from "../../llm_proxy/ui/web/static/chat/tools/index.js";
import { useChatCards } from "../../llm_proxy/ui/web/static/chat/useChatCards.js";
import { ref } from "vue";
import { FAMILIES } from "../../llm_proxy/ui/web/static/chat/tools/sandbox/linux.js";

// La VM elle-même (le Worker) et xterm.js, hors de portée de Node : le
// Worker note ce que la page lui demande, chaque démarrage attend `boot`.
const XTERM = "data:text/javascript," + encodeURIComponent(`
  export class Terminal { cols = 80; rows = 24; options = {}; loadAddon() {} open() {} onData() {} onResize() {} reset() {} write() {} }
  export class FitAddon { fit() {} }`);
vi.mock("../../llm_proxy/ui/web/static/chat/tools/sandbox/vendor.js", async (real) => ({
  imageUrl: (await real()).imageUrl,
  vendorUrl: async (path) => (path === "xterm.js" ? XTERM : `${path}?v=1`),
  vendorFetch: async (path) => (path.endsWith("manifest.json") ? JSON.stringify({ sdk: "uk/web.mjs" }) : ""),
}));
const machine = { log: [], boot: Promise.resolve(), fails: false, exec: {} };
class FakeWorker {
  terminate() { this.dead = true; }
  async postMessage(m) {
    const reply = (data) => { if (!this.dead) this.onmessage({ data }); };
    if (m.op === "start") {
      this.net = m.relay ? "ouvert" : "coupé";
      machine.distro = m.distro;
      await machine.boot;
      reply({ op: "started", persistent: false });
    } else if (m.op === "call") {
      const refused = m.method === "folder" && machine.fails;
      if (m.method === "folder" && !refused) this.folder = [...m.args[0].keys()].join();
      if (m.method === "exec") machine.log.push(`${m.args[0]} : réseau ${this.net}, dossier « ${this.folder || ""} »`);
      reply({ op: "reply", id: m.id, ok: !refused, error: "refusé", value: { log: new Uint8Array(), exitCode: 0, outputs: [], ...machine.exec } });
    }
  }
}

// Un dossier du disque, tel que showDirectoryPicker le donne.
function disk(tree) {
  const dir = (at) => ({
    kind: "directory", name: "projet", queryPermission: async () => "granted",
    entries: async function* () {
      for (const [name, v] of Object.entries(at)) yield [name, typeof v === "string" ? file(at, name) : dir(v)];
    },
    getDirectoryHandle: async (name, o) => dir(at[name] || (o && o.create && (at[name] = {}))),
    getFileHandle: async (name) => file(at, name),
  });
  const file = (at, name) => ({
    kind: "file", getFile: async () => new File([at[name]], name),
    createWritable: async () => ({ write: async (t) => { at[name] = t; }, close: async () => {} }),
  });
  return dir(tree);
}
const read = async (source) => (source.getFile ? await source.getFile() : source).text();

afterEach(async () => {
  delete window.showDirectoryPicker;
  linux.setFolders(() => null);
  linux.vm.relay = false;
  await linux.stop();
  Object.assign(machine, { log: [], boot: Promise.resolve(), fails: false, exec: {} });
  vi.unstubAllGlobals();
});

test("la VM lit la version du disque, celles écrites depuis comprises, jamais les dossiers ignorés", async () => {
  const tree = { "a.txt": "un", src: { "b.py": "deux" }, ".git": { config: "jeton" } };
  window.showDirectoryPicker = async () => disk(tree);
  const ws = await workspace.pickFolder();
  tree["a.txt"] = "changé dans un éditeur";
  const before = ws.rev;
  await workspace.apply(ws, "src/neuf/c.txt", "trois", () => assert.fail("rien à télécharger"));
  assert.notEqual(ws.rev, before, "une écriture appliquée se voit");
  const got = workspace.sources(ws);
  assert.deepEqual([...got.keys()].sort(), ["a.txt", "src/b.py", "src/neuf/c.txt"]);
  assert.equal(await read(got.get("a.txt")), "changé dans un éditeur");
  assert.equal(await read(got.get("src/neuf/c.txt")), "trois");
});

test("une écriture acceptée dans le dossier se signale (la VM, le compteur) ; une écriture refusée, non", async () => {
  const ws = workspace.openFolder([Object.assign(new File(["un"], "a.txt"), { webkitRelativePath: "projet/a.txt" })]);
  assert.deepEqual(install({ families: [{ key: "folder", label: "Dossier", tools: ["folder_write"] }],
                             tools: [{ name: "folder_write", settings: {}, spec: { type: "function", function: {
                               name: "folder_write", description: "", parameters: { type: "object", properties: {} } } } }] }), []);
  const conv = { id: "c1", messages: [] };
  const folderTick = ref(0);
  vi.stubGlobal("URL", Object.assign(class extends URL {}, { createObjectURL: () => "blob:x", revokeObjectURL() {} }));
  Object.assign(document, { body: { appendChild() {} }, createElement: () => ({ click() {}, remove() {} }) });
  const cards = useChatCards({ current: ref(conv), folders: new Map([["c1", ws]]), folderTick, modelEntry: () => ({}),
                               streaming: ref(false), status: ref(""), onPin() {}, respond() {} });
  for (const [action, ticks] of [["refuse", 0], ["apply", 1]]) {
    const m = { step: { calls: [], queue: [{ id: "q" }] } };
    m.waiting = { name: "folder_write", ...(await workspace.prepareWrite(ws, true, { path: "neuf.txt", content: "x" })) };
    await cards.cardAct(m, action);
    assert.equal(folderTick.value, ticks, action);
  }
});

test("sans accès au disque, la VM lit les fichiers de l'ouverture et les écritures téléchargées", async () => {
  const opened = Object.assign(new File(["un"], "a.txt"), { webkitRelativePath: "projet/a.txt" });
  const ws = workspace.openFolder([opened]);
  await workspace.apply(ws, "a.txt", "deux", () => {});
  assert.equal(await read(workspace.sources(ws).get("a.txt")), "deux");
});

test("le dossier n'est pas montré à la VM tant que son réseau est ouvert, et le modèle le sait", () => {
  const ws = { name: "projet" };
  linux.setFolders((conv) => (conv.id === "c1" ? ws : null));
  const state = (conv, open = ws) => FAMILIES[0].state({ conv, ws: open });
  const shown = PAGE_PROMPTS["family.linux.state_folder"], hidden = PAGE_PROMPTS["family.linux.state_folder_hidden"];
  assert.ok(shown && hidden);
  linux.vm.relay = true;
  for (const [conv, open, folder, text, cas] of [
    [{ id: "c1" }, ws, ws, shown, "réseau coupé"],
    [{ id: "c1", linuxNetwork: true }, ws, null, hidden, "réseau ouvert"],
    [{ id: "c2" }, null, null, "", "le dossier d'une autre conversation"],
  ]) {
    assert.equal(linux.folderOf(conv), folder, cas);
    for (const t of [shown, hidden]) assert.equal(state(conv, open).includes(t), t === text, cas);
  }
  linux.vm.relay = false;
  assert.equal(linux.folderOf({ id: "c1", linuxNetwork: true }), ws, "sans relais, la VM n'a pas de réseau");
});

// Ce que la page demande au navigateur pour démarrer la machine.
function browser() {
  vi.stubGlobal("Worker", FakeWorker);
  vi.stubGlobal("ResizeObserver", class { observe() {} });
  vi.stubGlobal("getComputedStyle", () => ({ getPropertyValue: () => "" }));
  vi.stubGlobal("fetch", async (url) => Response.json(String(url).endsWith("versions.json")
    ? { "linux.erofs": "db5a66eba01e" } : { path: "/relais" }));
  Object.assign(document, { head: { append() {} }, body: { append() {}, appendChild() {} }, documentElement: {},
                            createElement: () => ({ style: {}, append() {} }) });
}

test("run_shell : une commande qui échoue rappelle de chercher l'erreur, si l'outil `solution` est là et n'a pas servi", async () => {
  browser();
  const shell = FAMILIES[0].tools.find((t) => t.name === "run_shell");
  shell.settings = { timeout: 5, max_timeout: 10 };
  const log = new TextEncoder().encode("refus 17");
  const reminder = PAGE_PROMPTS["run_shell.failed"];
  assert.ok(reminder);
  for (const [exec, hosted, used, want, cas] of [
    [{ log, exitCode: 1 }, ["solution"], [], true, "un échec"],
    [{ log, exitCode: 0 }, ["solution"], [], false, "une commande qui réussit"],
    [{ exitCode: 1 }, ["solution"], [], false, "un échec sans rien à chercher"],
    [{ log, exitCode: 137 }, ["solution"], [], false, "une commande tuée à la fin de son délai"],
    [{ log, exitCode: 1 }, ["memory"], [], false, "l'outil n'est pas coché"],
    [{ log, exitCode: 1 }, ["solution"], [{ name: "solution" }], false, "déjà cherché dans cette réponse"],
  ]) {
    machine.exec = exec;
    const got = await shell.run({ script: "python3 x.py", terminal: false },
                                { conv: { id: "S" }, hosted, live: { tools: used } });
    assert.equal(got.includes(reminder), want, cas);
  }
});

test("la machine ne tient jamais à la fois le réseau et le dossier, ni le dossier d'une autre conversation", async () => {
  browser();
  const ws = workspace.openFolder([Object.assign(new File(["un"], "a.txt"), { webkitRelativePath: "projet/a.txt" })]);
  linux.setFolders((conv) => (conv.id === "A" ? ws : null));
  linux.vm.relay = true;
  const A = { id: "A", linuxNetwork: true };
  const run = (conv, name) => linux.exec(conv, name, { terminal: false });
  // Le réseau coupé pendant que la machine démarre avec : le script déjà demandé ne voit pas le dossier.
  let booted;
  machine.boot = new Promise((resolve) => { booted = resolve; });
  const first = run(A, "un");
  await vi.waitFor(() => assert.equal(linux.vm.status, "starting"));
  const cut = linux.setNetwork(A, false);
  booted();
  await Promise.all([first, cut]);
  await run(A, "deux");
  await linux.setNetwork(A, true);
  await run(A, "trois");
  await linux.setNetwork(A, false);
  await run(A, "quatre");
  // Le dossier de A ne peut pas être retiré : B ne s'en sert pas, et repart d'une machine neuve.
  machine.fails = true;
  await assert.rejects(run({ id: "B" }, "cinq"));
  await run({ id: "B" }, "six");
  // Son image se lit par plages, gardées une à une par le navigateur : le SDK
  // ne les garde pas si l'adresse a une requête (« ?v= »), et une image
  // changée est à une autre adresse.
  assert.match(machine.distro, /\/vendor\/@db5a66eba01e\/linux\/linux\.erofs$/);
  assert.deepEqual(machine.log, ["un : réseau ouvert, dossier «  »", "deux : réseau coupé, dossier « a.txt »",
    "trois : réseau ouvert, dossier «  »", "quatre : réseau coupé, dossier « a.txt »", "six : réseau coupé, dossier «  »"]);
});
