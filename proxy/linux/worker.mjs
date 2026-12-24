// Le WORKER de la VM Linux dans la page (docs/linux.md), servi sous
// vendor/linux/worker.js, lancé par chat/tools/sandbox/linuxvm.js : le
// noyau y tourne sans bloquer la page. Il charge le SDK d'unkernel et le
// pilote (vm.js) aux adresses que la page lui donne, ouvre le disque de
// données (la machine du compte, gardée dans ce navigateur : IndexedDB) et
// relaie les appels de la page au pilote.
//
// Page → Worker :
//   start {sdk, kernel, driver, distro, relay, disk, dir, ephemeral, cols, rows}
//   type {data}, resize {cols, rows}, redraw
//   call {id, method, args}            une méthode du pilote (CALLS)
// Worker → page :
//   started {persistent, notice}, fatal {error}, console {bytes}, note {text},
//   reply {id, ok, value | error}

const DISK_SIZE = 4 * 2 ** 30;       // octets ; seuls les blocs écrits sont gardés
// Les méthodes du pilote que la page appelle.
const CALLS = new Set(["open", "sync", "exec", "typeExec", "readFiles", "read", "list", "writeFile", "archive", "restore", "empty", "remove", "folder",
                       "ports", "http"]);

let vm = null, ready = false, early = "";   // les frappes d'avant le démarrage
let size = { cols: 80, rows: 24 };           // la dernière taille du terminal

// Un seul onglet garde la machine : les autres la démarrent en mémoire
// (le mode « snapshot » du disque de données). Le verrou vit avec le Worker,
// ou jusqu'à release() : {held, release}.
function lock(name) {
  if (!navigator.locks) return Promise.resolve({ held: false, release() {} });
  return new Promise((resolve) => {
    navigator.locks.request(name, { ifAvailable: true }, (held) => {
      if (!held) { resolve({ held: false, release() {} }); return undefined; }
      return new Promise((release) => resolve({ held: true, release }));
    });
  });
}

// Le disque de la machine : gardé si le verrou est là ; en mémoire sinon,
// ou si IndexedDB le refuse (navigation privée, quota, disque gardé d'un
// autre format, laissé intact) — le verrou est alors rendu.
async function openDisk(UK, name, template) {
  const onError = (e) => postMessage({ op: "note", text: `disque de la machine : ${(e && e.message) || e}` });
  const open = (mode) => UK.openDataDisk({ name, template, mode, size: DISK_SIZE, onError });
  const lk = await lock(name);
  if (lk.held) {
    try {
      return await open("persistent");
    } catch (e) {
      lk.release();
      const d = await open("snapshot");
      d.notice = String((e && e.message) || e);
      return d;
    }
  }
  return open("snapshot");
}

async function start(d) {
  size = { cols: d.cols, rows: d.rows };
  const UK = await import(d.sdk);
  const { createVM } = await import(d.driver);
  const support = await UK.checkSupport();
  if (!support.ok) {
    throw new Error(`ce navigateur ne peut pas faire tourner la VM (${support.problems.join(" ; ")}) : `
      + "il faut Chrome ou Edge 137+, Firefox 153+ ou Safari 27+");
  }
  // Le noyau, compilé une fois : il porte le modèle du disque de données.
  const kernel = await WebAssembly.compileStreaming(fetch(d.kernel));
  const data = await openDisk(UK, d.disk, UK.bundledBoot(kernel).datadisk);
  vm = await createVM(UK, { kernel, distro: d.distro, disks: [data], net: d.relay ? UK.wispBackend(d.relay) : undefined,
                            tz: Intl.DateTimeFormat().resolvedOptions().timeZone });
  // Le terminal : ce qu'affiche son pty, regroupé par 16 ms.
  let pending = [], timer = 0;
  vm.onConsole((chunk) => {
    pending.push(chunk);
    if (!timer) timer = setTimeout(() => {
      timer = 0;
      const bytes = new Uint8Array(pending.reduce((n, c) => n + c.length, 0));
      let o = 0;
      for (const c of pending) { bytes.set(c, o); o += c.length; }
      pending = [];
      postMessage({ op: "console", bytes }, [bytes.buffer]);
    }, 16);
  });
  vm.onNote((text) => postMessage({ op: "note", text }));
  await vm.ready();
  await vm.open(d.dir, { ...size, ephemeral: d.ephemeral });
  ready = true;
  if (early) { vm.type(new TextEncoder().encode(early)); early = ""; }
  postMessage({ op: "started", persistent: !!data.persistent, notice: data.notice || "" });
}

onmessage = async ({ data: d }) => {
  if (d.op === "start") {
    try { await start(d); } catch (e) { postMessage({ op: "fatal", error: String((e && e.message) || e) }); }
  } else if (d.op === "type") {
    if (ready) vm.type(new TextEncoder().encode(d.data));
    else early += d.data;
  } else if (d.op === "resize") {
    size = { cols: d.cols, rows: d.rows };
    if (vm) vm.resize(d.cols, d.rows);
  } else if (d.op === "redraw") {
    if (ready && vm.console.idle()) vm.redraw();
  } else if (d.op === "call" && CALLS.has(d.method)) {
    try {
      // La réponse : des octets → {log}, des fichiers (readFiles) → {outputs} ;
      // une réponse de serveur (http) porte les siens dans `body`.
      const r = await vm[d.method](...d.args);
      const value = r instanceof Uint8Array ? { log: r } : Array.isArray(r) ? { outputs: r } : r || {};
      postMessage({ op: "reply", id: d.id, ok: true, value },
                  [...[value.log, value.body].filter(Boolean).map((b) => b.buffer), ...(value.outputs || []).map((f) => f.bytes.buffer)]);
    } catch (e) {
      postMessage({ op: "reply", id: d.id, ok: false, error: String((e && e.message) || e) });
    }
  }
};
