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
import LinuxFiles from "../../llm_proxy/ui/web/static/chat/LinuxFiles.vue";
import ToFolder from "../../llm_proxy/ui/web/static/chat/ToFolder.vue";
import { artifactFiles } from "../../llm_proxy/ui/web/static/chat/artifacts.js";
import * as replies from "../../llm_proxy/ui/web/static/chat/replies.js";
import { mount, settle } from "./mount.mjs";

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
const machine = { log: [], boot: Promise.resolve(), fails: false, exec: {}, disk: {}, persistent: false, stuck: "", refused: "" };
class FakeWorker {
  terminate() { this.dead = true; }
  async postMessage(m) {
    const reply = (data) => { if (!this.dead) this.onmessage({ data }); };
    if (m.op === "start") {
      this.net = m.relay ? "ouvert" : "coupé";
      this.dir = m.dir;
      machine.distro = m.distro;
      machine.worker = this;
      await machine.boot;
      reply({ op: "started", persistent: machine.persistent });
    } else if (m.op === "call") {
      // Le disque : chemin → octets ; /work mène au dossier de la conversation, où « out » est un dossier.
      const [path, bytes] = m.args, { disk } = machine;
      if (m.method === machine.stuck) return;            // figée : pas de réponse
      if (m.method === "open") this.dir = path;
      const at = String(path).replace(/^\/work(?=\/)/, this.dir);
      const reads = m.method === "readFiles" || m.method === "read";
      const refused = (m.method === "folder" && machine.fails) || (reads && !(at in disk))
        || (m.method === "writeFile" && at.endsWith("/out")) || m.method === machine.refused;
      if (m.method === "writeFile" && !refused) disk[at] = bytes;
      const drop = (test) => { for (const p of Object.keys(disk)) if (test(p)) delete disk[p]; };
      if (m.method === "empty") drop((p) => p.startsWith(path + "/"));
      if (m.method === "remove" && !refused) drop((p) => path.some((d) => p === d || p.startsWith(d + "/")));
      if (m.method === "folder" && !refused) this.folder = [...m.args[0].keys()].join();
      if (m.method === "exec") machine.log.push(`${m.args[0]} : réseau ${this.net}, dossier « ${this.folder || ""} »`);
      const absent = reads && m.method !== machine.refused;
      reply({ op: "reply", id: m.id, ok: !refused, error: absent ? `« ${path} » n’existe pas` : "refusé", value: { log: new Uint8Array(), exitCode: 0,
        outputs: reads ? [{ name: path, bytes: disk[at] }] : [], ...machine.exec,
        ...(m.method === "list" ? { files: Object.keys(disk).filter((p) => p.startsWith(path + "/"))
          .map((p) => ({ path: p.slice(path.length + 1), size: disk[p].length, at: 1 })), more: false } : {}) } });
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
    getDirectoryHandle: async (name, o) => dir(held(at, name, "object", o) || (at[name] = {})),
    getFileHandle: async (name, o) => { held(at, name, "string", o); return file(at, name); },
  });
  const held = (at, name, type, o) => {
    if (name in at && (typeof at[name] === "object" && !(at[name] instanceof Uint8Array) ? "object" : "string") !== type) {
      throw new DOMException("autre chose", "TypeMismatchError");
    }
    if (!(name in at) && !(o && o.create)) throw new DOMException("absent", "NotFoundError");
    return at[name];
  };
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
  Object.assign(machine, { log: [], boot: Promise.resolve(), fails: false, exec: {}, disk: {}, persistent: false, stuck: "", refused: "" });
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

test("un fichier produit ou un artifact s'enregistre dans le dossier ; rien n'y est remplacé sans le dire", async () => {
  const tree = { "a.csv": "ancien", docs: {}, lib: { "x.js": "1" } };
  window.showDirectoryPicker = async () => disk(tree);
  const folders = new Map([["A", await workspace.pickFolder()]]), A = { id: "A", messages: [] };
  tree["tard.txt"] = "créé depuis l'ouverture";
  const folderTick = ref(0), current = ref(A);
  const cards = useChatCards({ current, folders, folderTick, modelEntry: () => null, streaming: ref(false), status: ref("") });
  const opened = cards.writableFolder.value;
  assert.ok(opened);
  const out = (name, content) => (...known) => cards.outIntoFolder({ name, content }, known);
  assert.deepEqual(await out("a.csv", "neuf")(), ["a.csv"]);
  assert.deepEqual(await out("tard.txt", "neuf")(), ["tard.txt"], "le disque fait foi");
  assert.deepEqual([tree["a.csv"], tree["tard.txt"], folderTick.value], ["ancien", "créé depuis l'ouverture", 0]);
  assert.match(await workspace.read(folders.get("A"), { path: "a.csv" }), /ancien/);
  assert.deepEqual(await out("a.csv", "neuf")("a.csv"), []);
  assert.deepEqual([tree["a.csv"], folderTick.value], ["neuf", 1], "la VM et le compteur suivent");
  const ws = folders.get("A"), before0 = [ws.count, ws.rev];
  assert.match(await workspace.read(ws, { path: "a.csv" }), /neuf/, "le modèle lit la nouvelle version");
  assert.deepEqual(await out("image/p.png", new Uint8Array([137, 0, 1]))(), []);
  assert.deepEqual([...tree.image["p.png"]], [137, 0, 1]);
  assert.deepEqual([ws.count, ws.rev > before0[1]], [before0[0] + 1, true]);
  assert.ok(workspace.sources(ws).has("image/p.png"), "la VM le voit");
  assert.match(await workspace.read(ws, { path: "image/p.png" }), /^Error/, "un binaire reste un binaire");

  // Un projet : dans son dossier, en entier ou pas du tout.
  const version = { type: "project", files: [{ path: "x.js", content: "2" }, { path: "src/y.js", content: "3" }] };
  const project = (...known) => cards.intoFolder(async () => artifactFiles({ id: "lib" }, version), known);
  assert.deepEqual(await project(), ["lib/x.js"]);
  assert.deepEqual(tree.lib, { "x.js": "1" });
  tree.lib.src = { "y.js": "apparu entre-temps" };
  assert.deepEqual(await project("lib/x.js"), ["lib/x.js", "lib/src/y.js"], "seul ce qui a été annoncé se remplace");
  assert.deepEqual(tree.lib, { "x.js": "1", src: { "y.js": "apparu entre-temps" } });
  assert.deepEqual(await project("lib/x.js", "lib/src/y.js"), []);
  assert.deepEqual(tree.lib, { "x.js": "2", src: { "y.js": "3" } });

  const before = JSON.stringify(tree);
  for (const [name, why] of [["../dehors.txt", /chemin/], ["docs", /même nom/], ["a.csv/b", /même nom/]]) {
    assert.equal(await out(name, "z")(name), null, name);
    assert.match(replies.said("A"), why, name);
  }
  assert.equal(await cards.outIntoFolder({ name: "perdu.txt", source: { tool: "inconnu", ref: "x" } }, []), null);
  assert.match(replies.said("A"), /introuvable/);
  const refused = [];
  ws.root.queryPermission = async () => "prompt";
  ws.root.requestPermission = async (o) => { refused.push(o.mode); return "denied"; };
  assert.equal(await out("b.txt", "z")(), null);
  assert.deepEqual([refused, /refusée/.test(replies.said("A"))], [["readwrite"], true]);
  ws.root.requestPermission = async () => "granted";
  assert.equal(await cards.intoFolder(async () => { folders.delete("A"); return [{ path: "b.txt", content: "z" }]; }, []), null);
  assert.match(replies.said("A"), /fermé/, "fermé pendant la lecture du fichier");
  assert.equal(JSON.stringify(tree), before);
  folders.set("A", await workspace.pickFolder());
  folderTick.value++;
  assert.ok(cards.writableFolder.value && cards.writableFolder.value !== opened, "un autre dossier : la question posée tombe");
  folders.set("A", { ...ws, root: null });
  folderTick.value++;
  assert.equal(cards.writableFolder.value, 0, "sans accès au disque, il se télécharge");
  replies.say("A", "");
});

test("une écriture arrêtée en route (échec, dossier fermé) : ce qui est écrit se signale quand même", async () => {
  const tree = { "a.txt": "un" };
  window.showDirectoryPicker = async () => disk(tree);
  const ws = await workspace.pickFolder(), folderTick = ref(0);
  const folders = new Map([["A", ws]]);
  const cards = useChatCards({ current: ref({ id: "A", messages: [] }), folders, folderTick,
                               modelEntry: () => null, streaming: ref(false), status: ref("") });
  const real = ws.root.getFileHandle;
  ws.root.getFileHandle = async (name, o) => { if (name === "c.txt" && o) throw new Error("disque plein"); return real(name, o); };
  const both = (n) => async () => [{ path: "b.txt", content: n }, { path: "c.txt", content: n }];
  assert.equal(await cards.intoFolder(both("2"), []), null);
  assert.match(replies.said("A"), /disque plein/);
  assert.deepEqual([tree["b.txt"], ws.count, folderTick.value], ["2", 2, 1]);
  ws.root.getFileHandle = async (name, o) => { if (o) folders.delete("A"); return real(name, o); };
  assert.equal(await cards.intoFolder(both("3"), ["b.txt"]), null);
  assert.match(replies.said("A"), /fermé/);
  assert.deepEqual([tree["b.txt"], tree["c.txt"], folderTick.value], ["3", undefined, 2]);
  replies.say("A", "");
});

test("le bouton du dossier demande avant de remplacer, et ne reste pas armé", async () => {
  const asked = [];
  let answer = ["a.csv"];
  const { panel } = mount(ToFolder, { name: "a.csv", put: async (known) => { asked.push(known); return answer; } });
  await panel.save();
  assert.equal(panel.state.value, "ask");
  panel.leave();
  await panel.save();
  assert.deepEqual(asked, [[], []], "quitté : la question revient");
  answer = [];
  await panel.save();
  assert.deepEqual([asked.at(-1), panel.state.value], [["a.csv"], "done"]);
  // Recliqué pendant la coche : elle ne lève pas l'attente en s'effaçant.
  vi.useFakeTimers();
  try {
    await panel.save();
    let end;
    answer = new Promise((r) => { end = r; });
    const saving = panel.save();
    vi.advanceTimersByTime(5000);
    assert.equal(panel.state.value, "busy");
    end(null);
    await saving;
    assert.equal(panel.state.value, "", "refusé");
  } finally { vi.useRealTimers(); }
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

test("une conversation au réseau réglé autrement n'efface pas les fichiers qu'une autre n'a qu'en mémoire", async () => {
  browser();
  linux.vm.relay = true;
  machine.persistent = true;
  const secret = { id: "A", incognito: true }, B = { id: "B", linuxNetwork: true };
  const run = (conv) => linux.exec(conv, "ls", { terminal: false });
  await linux.writeFile(secret, "a.txt", "un");
  await assert.rejects(run(B), /en mémoire/);
  assert.equal(await linux.readFile(secret, "a.txt"), "un");
  assert.equal((await run({ id: "C" })).exitCode, 0, "même réglage : la machine se partage");
  await linux.writeFile(secret, "a.txt", "un");
  await assert.rejects(linux.restart({ id: "C" }, { wipe: true }), /en mémoire/);
  assert.equal(linux.vm.owner, "A", "refusé, il ne prend pas non plus le terminal");
  assert.equal(await linux.readFile(secret, "a.txt"), "un", "ni par un redémarrage demandé ailleurs");
  const C = { id: "C" };
  await run(C);
  await assert.rejects(linux.setNetwork(C, true), /en mémoire/);
  assert.equal(!!C.linuxNetwork, false, "refusé, le réglage reste ce qu'il était");
  secret.linuxNetwork = true;
  assert.equal((await run(secret)).exitCode, 0, "elle-même peut la redémarrer");
  assert.equal((await run(B)).exitCode, 0);
  await linux.forget("A");
  assert.equal((await run({ id: "C" })).exitCode, 0, "incognito quittée : plus rien à garder");
});

test("les fichiers de /work : ceux de la conversation, en arborescence, relus à la fin d'un script, ouverts un à un", async () => {
  browser();
  const A = { id: "A", messages: [] };
  await linux.writeFile({ id: "B", messages: [] }, "autre.txt", "b");
  await linux.writeFile(A, "src/a.py", "print(1)");
  await linux.writeFile(A, "src/lib/b.py", "");
  const opened = [];
  const { panel } = mount(LinuxFiles, { conv: A, onOpen: (f) => opened.push([f.name, new TextDecoder().decode(f.content)]) });
  const rows = () => panel.rows.value.map((r) => r.key + (r.dir ? "/" : ` ${r.file.size}`));
  await settle();
  assert.deepEqual(rows(), ["src/", "src/lib/", "src/lib/b.py 0", "src/a.py 8"], "rien d'une autre conversation");
  panel.toggle("src/lib");
  assert.deepEqual(rows(), ["src/", "src/lib/", "src/a.py 8"], "un dossier se replie");
  machine.disk["/conversations/A/c.txt"] = new TextEncoder().encode("neuf");
  await linux.exec(A, "ls", { terminal: false });
  await settle();
  assert.ok(rows().includes("c.txt 4"), rows().join());
  const file = panel.rows.value.at(-1).file;
  await panel.open(file);
  assert.deepEqual(opened, [["c.txt", "neuf"]]);
  delete machine.disk["/conversations/A/c.txt"];
  await panel.open(file);
  assert.match(panel.error.value, /n’existe pas/);
  assert.equal(panel.reading.value, "", "un échec laisse ouvrir les autres");
  machine.disk["/conversations/A/c.txt"] = new Uint8Array();
  machine.exec = { outputs: [{ name: "/conversations/A/c.txt/dedans", bytes: new Uint8Array([1]) }] };
  await panel.open(file);
  assert.match(panel.error.value, /plus un fichier/, "devenu un dossier");
});

test("les pièces jointes sont dans /work sans être demandées, une fois chacune : ce qui y a changé reste", async () => {
  browser();
  machine.persistent = true;
  const text = (name, data) => ({ kind: "text", name, data });
  const A = { id: "A", messages: [
    { id: "m1", role: "user", attachments: [text("a.py", "un"), text('l"été".csv', "x"), text("../../etc/passwd", "p"),
      { kind: "file", name: "b.bin", data: "data:application/octet-stream;base64,AAH/" },
      { kind: "image", name: "ailleurs.png", data: "https://exemple.fr/x.png" }, text("..", "z"), text("out", "z")] },
    { id: "r1", role: "assistant", attachments: [{ kind: "image", name: "produite.png", data: "data:image/png;base64,iVBO" }] }] };
  const work = (conv) => Object.fromEntries(Object.entries(machine.disk).filter(([p]) => p.startsWith(`/conversations/${conv}/`))
    .map(([p, b]) => [p.split("/").slice(3).join("/"), p.endsWith(".bin") ? [...b].join() : new TextDecoder().decode(b)]));
  const run = (conv) => linux.exec(conv, "ls", { terminal: false });
  await run(A);
  const first = { "a.py": "un", "l'été'.csv": "x", passwd: "p", "b.bin": "0,1,255" };
  assert.deepEqual(work("A"), first, "sous le nom que lit le modèle, dans /work seulement ; un nom impossible n'arrête rien");
  assert.match(linux.vm.note, /« out »/);
  assert.doesNotMatch(linux.vm.note, /ailleurs/, "une adresse d'un autre site n'est pas même demandée");

  await linux.writeFile(A, "a.py", "corrigé");
  delete machine.disk["/conversations/A/b.bin"];
  await run({ id: "B", messages: [] });
  assert.deepEqual(work("B"), {}, "rien dans une autre conversation");
  await linux.restart(A);
  await linux.stop();
  await run(A);
  assert.deepEqual(work("A"), { "a.py": "corrigé", "l'été'.csv": "x", passwd: "p" }, "ni refait, ni remis, machine redémarrée comprise");

  A.messages.push({ id: "m2", role: "user", attachments: [text("a.py", "deux")] });
  assert.equal(await linux.readFile(A, "a.py"), "deux", "joint de nouveau : la nouvelle version, pour tous les outils");
  await linux.restart(A, { wipe: true });
  assert.deepEqual(work("A"), { ...first, "a.py": "deux" }, "/work vidé : elles y reviennent");
  await linux.stop();
  await linux.restart(A, { wipe: true });
  assert.deepEqual(work("A"), { ...first, "a.py": "deux" }, "de même, machine arrêtée");

  await linux.writeFile(A, "a.py", "corrigé");
  const [record] = Object.keys(machine.disk).filter((p) => p.includes("/A") && !p.includes("/A/"));
  for (const [cas, spoil] of [["lecture en échec", () => { machine.refused = "readFiles"; }], ["tronqué", () => { machine.disk[record] = new Uint8Array(); }]]) {
    spoil();
    assert.equal((await run(A)).exitCode, 0, cas);
    machine.refused = "";
    assert.equal(work("A")["a.py"], "corrigé", `relevé des copies illisible (${cas}) : rien n'est écrasé`);
    assert.notEqual(linux.vm.note, "", cas);
    await run({ id: "B", messages: [] });
    assert.equal(linux.vm.note, "", "la note d'une conversation ne suit pas dans une autre");
  }
  await linux.restart(A, { wipe: true });
  assert.deepEqual(work("A"), { ...first, "a.py": "deux" }, "« Repartir de zéro » remet tout");

  await linux.forget("A");
  assert.deepEqual(Object.keys(machine.disk).filter((p) => p.includes("/A")), [], "conversation supprimée : rien n'en reste");
});

test("conversation supprimée alors que la machine ne le peut pas : son dossier part au démarrage suivant", async () => {
  browser();
  machine.persistent = true;
  const left = () => Object.keys(machine.disk).filter((p) => p.startsWith("/conversations/A"));
  for (const refused of ["remove", "sync"]) {
    await linux.writeFile({ id: "A" }, "a.txt", "un");
    machine.refused = refused;
    await linux.forget("A");
    await linux.stop();
    machine.refused = "";
    machine.disk["/conversations/A/a.txt"] ||= new Uint8Array([1]);     // sans sync, l'effacement est perdu
    await linux.exec({ id: "B" }, "ls", { terminal: false });
    assert.deepEqual(left(), [], refused);
  }
});

test("machine figée : un second arrêt n'attend pas ses écritures, et le premier ne coupe pas la suivante", async () => {
  browser();
  const run = () => linux.exec({ id: "A" }, "ls", { terminal: false });
  await run();
  machine.stuck = "sync";
  const first = linux.stop();
  await linux.stop();
  assert.equal(linux.vm.status, "off");
  machine.stuck = "";
  const next = run();
  await first;
  assert.equal((await next).exitCode, 0);
  assert.equal(linux.vm.status, "ready");
});

test("une pièce jointe gardée par le proxy et injoignable n'arrête rien et revient ; machine arrêtée ou en échec, plus rien n'est demandé", async () => {
  browser();
  const page = globalThis.fetch, asked = [];
  let answer = async () => new Response(null, { status: 503 });
  vi.stubGlobal("fetch", async (url) => (String(url).startsWith("/ui/assets/") ? (asked.push(url), answer()) : page(url)));
  const kept = (n) => ({ kind: "file", name: `${n}.pdf`, data: `/ui/assets/${n}` });
  const conv = (id, ...names) => ({ id, messages: [{ id: "m1", role: "user", attachments: names.map(kept) }] });
  const P = conv("P", "p1"), run = (c = P) => linux.exec(c, "ls", { terminal: false });
  assert.equal((await run()).exitCode, 0);
  assert.match(linux.vm.note, /p1\.pdf/);
  answer = async () => new Response(new Uint8Array([7]));
  await run();
  assert.deepEqual([[...machine.disk["/conversations/P/p1.pdf"]], linux.vm.note], [[7], ""]);

  let free;
  answer = () => new Promise((resolve) => { free = () => resolve(new Response(new Uint8Array([8]))); });
  for (const [cas, halt] of [["arret", () => linux.stop()], ["panne", () => machine.worker.onmessage({ data: { op: "fatal", error: "panne" } })]]) {
    asked.length = 0;
    free = null;
    const cut = assert.rejects(run(conv(cas, `${cas}-1`, `${cas}-2`)), Error, cas);
    await vi.waitFor(() => assert.ok(free));
    await halt();
    free();
    await cut;
    assert.deepEqual(asked, [`/ui/assets/${cas}-1`]);
  }
});
