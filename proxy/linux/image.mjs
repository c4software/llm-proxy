// L'IMAGE de la VM Linux, et ce que la page en charge (vendor/linux/).
// Lancé par l'étape `linux` de proxy/Dockerfile (proxy/linux/build.sh pour
// une machine de développement), depuis proxy/wasm, où unkernel est
// installé :
//
//   node ../linux/image.mjs <invité> <sortie>
//       <invité> : linux.erofs et packages.txt (tree.mjs, puis l'étape
//       `linux-erofs`). L'image est démarrée par le pilote (vm.mjs), sur un
//       disque de données neuf, et vérifiée — un script, un fichier fourni,
//       /out, une commande tapée dans le terminal, la file des appels, le
//       dossier ouvert, les outils annoncés au modèle, un fichier gardé d'un
//       démarrage à l'autre : une image cassée fait échouer le build, pas la
//       page. <sortie> reçoit :
//         unkernel-<version>/  le SDK pour le navigateur tel que publié
//                            (web.mjs, _chunks/, unkernel.wasm : le noyau,
//                            GPL-2.0 ; le SDK, MIT) ; la version dans le nom :
//                            ses modules s'importent entre eux sans empreinte
//         linux.erofs        le système, en lecture seule
//         vm.js, worker.js   le pilote (vm.mjs) et le Worker de la page (worker.mjs)
//         manifest.json      version d'unkernel, chemin du SDK, temps de démarrage, paquets
//         versions.json      l'empreinte de chaque fichier (?v= de la page)
//         packages.txt, LICENSE-*, THIRD-PARTY.md
import { createHash } from "node:crypto";
import { copyFile, mkdir, readdir, readFile, rm, writeFile, stat } from "node:fs/promises";
import { createRequire } from "node:module";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const args = process.argv.slice(2);
const require = createRequire(join(process.cwd(), "/"));
const ukDir = dirname(require.resolve("unkernel/package.json"));
const UK = await import(require.resolve("unkernel/node"));
const ukVersion = JSON.parse(await readFile(join(ukDir, "package.json"), "utf8")).version;

// Ce que la description de run_shell annonce, essayé si le paquet est dans l'image.
const PROMISED = {
  "ripgrep": "echo oui > r.txt && rg -q oui r.txt",
  "tcc": "printf 'int puts(const char *); int main(void) { return puts(\"c\") < 0; }' > t.c && tcc t.c -o t && ./t",
  "py3-pandas": "python3 -c 'import numpy.testing, pandas.testing'",
  "py3-openpyxl": `python3 -c "import pandas as p; p.DataFrame({'a': [1, 2]}).to_excel('t.xlsx'); assert p.read_excel('t.xlsx').a.sum() == 3"`,
  "py3-matplotlib": `python3 -c "import matplotlib.pyplot as t; t.plot([1, 2]); t.savefig('t.png')"`,
  "py3-reportlab": `python3 -c "from reportlab.pdfgen.canvas import Canvas; c = Canvas('t.pdf'); c.drawString(72, 72, 'bonjour'); c.save()"`,
  "poppler-utils": "[ ! -f t.pdf ] || pdftotext t.pdf - | grep -q bonjour",
};
const MEMORY_MIB = 512;              // l'invité de la vérification (la page prend le défaut du SDK)

function fail(message) {
  console.error(message);
  process.exit(1);
}

// Les modules du SDK pour le navigateur : web.mjs et ce qu'il importe, de
// proche en proche (chemins relatifs à dist/).
async function webModules(dist) {
  const seen = new Set(["web.mjs"]);
  for (const f of seen) {
    const code = await readFile(join(dist, f), "utf8");
    for (const [, spec] of code.matchAll(/(?:\bfrom\s*|\bimport\s*\(?\s*)["'](\.\.?\/[^"']+)["']/g)) {
      seen.add(join(dirname(f), spec));
    }
  }
  return [...seen];
}

// Un magasin aussi lent qu'IndexedDB pour le disque de la page (CowDisk) :
// `blocks`, ce que ses vidanges ont fini d'écrire.
const slowStore = (blocks = new Map()) => ({
  blocks,
  open: async () => ({ keys: new Set(blocks.keys()), initialized: true }),
  getBlocks: async (wanted) => new Map(wanted.filter((b) => blocks.has(b)).map((b) => [b, blocks.get(b)])),
  save: async (puts, dels) => {
    await new Promise((done) => setTimeout(done, 50));
    for (const [b, bytes] of puts) blocks.set(b, bytes.slice());
    for (const b of dels) blocks.delete(b);
  },
  clear: async () => blocks.clear(),
});

async function vendor(guestArg, outArg) {
  const { createVM } = await import("./vm.mjs");
  const guest = resolve(guestArg), out = resolve(outArg);
  await rm(out, { recursive: true, force: true });
  await mkdir(out, { recursive: true });
  const sdk = `unkernel-${ukVersion}`;
  for (const f of [...await webModules(join(ukDir, "dist")), "unkernel.wasm"]) {
    await mkdir(dirname(join(out, sdk, f)), { recursive: true });
    await copyFile(join(ukDir, "dist", f), join(out, sdk, f));
  }
  for (const [from, to] of [["LICENSE", "LICENSE-unkernel"], ["LICENSE-MIT", "LICENSE-unkernel-sdk"], ["THIRD-PARTY.md", "THIRD-PARTY.md"]]) {
    await copyFile(join(ukDir, from), join(out, to));
  }
  await copyFile(join(HERE, "vm.mjs"), join(out, "vm.js"));
  await copyFile(join(HERE, "worker.mjs"), join(out, "worker.js"));
  await copyFile(join(guest, "linux.erofs"), join(out, "linux.erofs"));
  await copyFile(join(guest, "packages.txt"), join(out, "packages.txt"));

  // La vérification, comme la page démarre la machine : le noyau publié,
  // l'image, le même disque de données, tiré du modèle du noyau.
  const kernel = await WebAssembly.compile(await readFile(join(out, sdk, "unkernel.wasm")));
  const base = UK.SparseBase.fromKwsparse(await UK.readKwsparse(UK.bundledBoot(kernel).datadisk));
  let store = slowStore();
  const boot = async () => {
    const disk = new UK.CowDisk(base, { store });
    await disk.open();
    const vm = await createVM(UK, { kernel, distro: join(out, "linux.erofs"), disks: [disk],
                                    memoryMiB: MEMORY_MIB, tz: "Europe/Paris" });
    await vm.ready().catch((e) => fail(`La VM ne démarre pas : ${e.message}`));
    await vm.open("/conversations/build");
    // Le terminal reçoit une commande dès qu'il est ouvert (son invite attendue).
    const first = await vm.typeExec("echo prêt", { timeout: 30 });
    if (!new TextDecoder().decode(first.log || new Uint8Array(0)).includes("prêt")) {
      fail(`terminal : la première commande n'a pas tourné (${JSON.stringify(first)})`);
    }
    return vm;
  };
  const t = performance.now();
  let vm = await boot();
  const bootMs = Math.round(performance.now() - t);
  const r = await vm.exec("python3 -c 'print(6 * 7)'; cat in/a.txt; uname -m; echo ok > /out/r.txt",
    { inputs: [{ name: "in/a.txt", bytes: new TextEncoder().encode("fourni\n") }], out: true });
  const log = new TextDecoder().decode(r.log);
  const got = r.outputs.map((f) => `${f.name}=${new TextDecoder().decode(f.bytes).trim()}`).join(",");
  if (r.exitCode !== 0 || !/^42\nfourni\naarch64\n$/.test(log) || got !== "r.txt=ok") {
    fail(`vérification échouée (code ${r.exitCode}, sortie ${JSON.stringify(log)}, /out ${got})`);
  }
  // /work est un lien : son contenu se lit quand même (shell_grep, shell_read).
  const listed = (await vm.readFiles("/work")).map((f) => f.name);
  if (!listed.includes("/work/in/a.txt")) fail(`readFiles(/work) : ${JSON.stringify(listed)}`);
  // Un lien vers un fichier se lit comme le fichier.
  await vm.exec("ln -sf in/a.txt lien", { timeout: 30 });
  const linked = await vm.readFiles("/work/lien", { maxFiles: 1 });
  if (linked.length !== 1 || new TextDecoder().decode(linked[0].bytes) !== "fourni\n") fail("readFiles(lien) : le fichier visé n'est pas lu");
  // La liste de /work et un fichier, hors de la file : pendant qu'un script tourne.
  await vm.exec("mkdir -p 'un dossier/.git'; echo é > 'un dossier/é \"1\".txt'; echo x > 'un dossier/.git/config'; echo n > $'saut\n1 1 ligne '; touch -d 1969-07-21 ancien", { timeout: 30 });
  let finished = false;
  const script = vm.exec("sleep 3", { timeout: 30 }).then(() => { finished = true; });
  const inside = await vm.list("/work"), one = inside.files.find((f) => f.path === 'un dossier/é "1".txt');
  if (!one || one.size !== 3 || Math.abs(one.at - Date.now() / 1000) > 300 || inside.more || inside.files.some((f) => f.path.includes(".git"))
      || !inside.files.some((f) => f.path === "saut\n1 1 ligne ")
      || !inside.files.some((f) => f.path === "ancien" && f.at < 0)) fail(`list : ${JSON.stringify(inside)}`);
  if (new TextDecoder().decode((await vm.read(`/work/${one.path}`))[0].bytes) !== "é\n" || finished) fail("read : le fichier n'est pas lu pendant un script");
  const cut = await vm.list("/work", 1);
  if (cut.files.length !== 1 || !cut.more) fail(`list bornée : ${JSON.stringify(cut)}`);
  await script;
  const typed = await vm.typeExec("echo tape; false", { timeout: 30 });
  const shown = new TextDecoder().decode(typed.log || new Uint8Array(0));
  if (typed.exitCode !== 1 || !shown.includes("tape")) fail(`terminal : vérification échouée (${JSON.stringify(typed)})`);
  const names = (await readFile(join(guest, "packages.txt"), "utf8")).split("\n").map((l) => l.split(" - ")[0].replace(/-[^-]+-r\d+$/, ""));
  // L'heure est celle du fuseau donné, pour le modèle comme dans le terminal.
  const hour = "date -d @0 +%H:%M; python3 -c 'import time; print(time.strftime(\"%H:%M\", time.localtime(0)))'";
  for (const method of names.includes("tzdata") ? ["exec", "typeExec"] : []) {
    const at = new TextDecoder().decode((await vm[method](hour, { timeout: 30 })).log).trim();
    if (!/^01:00\s+01:00$/.test(at)) fail(`fuseau horaire (${method}) : ${JSON.stringify(at)}`);
  }
  const blank = await vm.typeExec("# rien", { timeout: 10 });
  if (blank.running || blank.busy) fail(`terminal : une ligne sans commande ne revient pas (${JSON.stringify(blank)})`);
  // Un dossier changé pendant un script ne le déplace pas : open() attend son tour.
  const during = vm.exec("sleep 1; pwd -P", { timeout: 30 });
  const moved = vm.open("/conversations/autre");
  const where = new TextDecoder().decode((await during).log).trim();
  await moved;
  const after = new TextDecoder().decode((await vm.exec("pwd -P", { timeout: 30 })).log).trim();
  if (where !== "/conversations/build" || after !== "/conversations/autre") fail(`dossiers : ${where} puis ${after}`);
  await vm.exec("head -c 2000 /dev/zero > big", { timeout: 30 });
  if (!(await vm.readFiles("/work/big", { maxSize: 1000 }).then(() => false, (e) => /plus de 1000 octets/.test(e.message)))) {
    fail("un fichier trop gros n'est pas refusé");
  }
  // Un serveur de l'invité, joint pendant qu'une commande tourne : la
  // redirection suivie, son cookie gardé pour la requête suivante, ceux de
  // deux requêtes simultanées aussi ; jamais hors de la machine.
  await vm.writeFile("/work/srv.py", new TextEncoder().encode(`import http.server, threading
both = threading.Barrier(2, timeout=20)
class H(http.server.BaseHTTPRequestHandler):
    def answer(s, code, body=b"", **h):
        s.send_response(code)
        for k, v in h.items(): s.send_header(k.replace("_", "-"), v)
        s.send_header("content-length", str(len(body))); s.end_headers(); s.wfile.write(body)
    def do_GET(s):
        if s.path in ("/c1", "/c2"): both.wait(); return s.answer(200, set_cookie=f"{s.path[1:]}=1")
        if s.path == "/oubli": return s.answer(200, set_cookie="c1=; Max-Age=0")
        if s.path == "/ailleurs": return s.answer(302, location="https://exemple.invalid/")
        s.answer(200, f"{s.path} {s.headers['cookie']}".encode(), x_essai="oui")
    def do_POST(s):
        got = s.rfile.read(int(s.headers["content-length"])).decode()
        s.answer(303, location="/lu", set_cookie=f"recu={got}-{s.headers['x-jeton']}; HttpOnly")
    do_DELETE = do_POST
http.server.ThreadingHTTPServer(("127.0.0.1", 8123), H).serve_forever()
`));
  await vm.exec("(setsid python3 srv.py >/dev/null 2>&1 &); for i in $(seq 100); do netstat -ltn | grep -q :8123 && break; sleep .1; done", { timeout: 30 });
  if (!(await vm.ports()).ports.includes(8123)) fail("ports : le serveur de l'invité n'est pas vu");
  let over = false;
  const busy = vm.exec("sleep 2", { timeout: 30 }).then(() => { over = true; });
  const told = async (...request) => { const a = await vm.http(8123, ...request); return [a.status, a.path, new TextDecoder().decode(a.body), new Headers(a.headers).get("x-essai")].join(" | "); };
  const answers = [await told("/a?b=1")];
  for (const method of ["POST", "DELETE"]) answers.push(await told("/x", { method, headers: [["x-jeton", method]], body: new TextEncoder().encode("un") }));
  answers.push(await told("/b"));
  if (over || answers.join("\n") !== "200 | /a?b=1 | /a?b=1 None | oui\n200 | /lu | /lu recu=un-POST | oui\n200 | /lu | /lu recu=un-DELETE | oui\n200 | /b | /b recu=un-DELETE | oui") {
    fail(`http : ${over ? "attend la commande en cours" : JSON.stringify(answers)}`);
  }
  await busy;
  for (const [port, path] of [[8124, "/"], [8123, "/ailleurs"]]) {
    if (!(await vm.http(port, path).then(() => false, () => true))) fail(`http : pas d'erreur pour ${port}${path}`);
  }
  await Promise.all([vm.http(8123, "/c1"), vm.http(8123, "/c2")]);
  // Dans l'ordre alphabétique : celui des deux simultanées dépend de leur course.
  const cookies = async () => (await told("/d")).split(" | ")[2].slice("/d ".length).split("; ").sort().join("; ");
  const jar = [await cookies()];
  await vm.http(8123, "/oubli");
  jar.push(await cookies());
  if (jar.join("\n") !== "c1=1; c2=1; recu=un-DELETE\nc2=1; recu=un-DELETE") fail(`http, cookies : ${JSON.stringify(jar)}`);
  // Le dossier ouvert : lu sous /folder, jamais écrit ; un autre prend sa
  // place aussitôt, même démonté entre-temps ; fermé, plus rien ne s'y lit.
  const opened = (text) => vm.folder(new Map([["src/a.txt", new File([text], "a.txt", { lastModified: 1e12 })]]));
  const seen = [];
  const look = async (script) => {
    const r2 = await vm.exec(script, { timeout: 30 });
    seen.push(`${r2.exitCode} ${new TextDecoder().decode(r2.log).trim()}`);
  };
  await opened("ouvert");
  await look("cat /folder/src/a.txt");
  await look("echo x > /folder/src/a.txt || cat /folder/src/a.txt");
  await opened("un autre dossier");
  await look("cat /folder/src/a.txt; umount /folder");
  await opened("remonté");
  await look("cat /folder/src/a.txt");
  await vm.folder(new Map());
  await look("cat /folder/src/a.txt");
  if (seen[0] !== "0 ouvert" || !/Read-only[^]*ouvert$/.test(seen[1]) || seen[2] !== "0 un autre dossier"
      || seen[3] !== "0 remonté" || !seen[4].startsWith("1 ")) fail(`/folder : ${JSON.stringify(seen)}`);
  for (const [name, script] of Object.entries(PROMISED).filter(([n]) => names.includes(n))) {
    const tried = await vm.exec(script, { timeout: 120 });
    if (tried.exitCode) fail(`${name} ne marche pas (${tried.exitCode}) : ${new TextDecoder().decode(tried.log)}`);
  }
  // Arrêtée dès que sync() rend la main, la machine a tout gardé.
  await vm.sync();
  await vm.exec("echo dernier >> /conversations/build/out/r.txt", { timeout: 30 });
  await vm.sync();
  store = slowStore(new Map(store.blocks));
  vm.destroy();
  vm = await boot();
  const kept = await vm.exec("cat /work/out/r.txt", { timeout: 30 });
  if (new TextDecoder().decode(kept.log) !== "ok\ndernier\n") fail("le disque de données n'a pas gardé /work d'un démarrage à l'autre");
  vm.destroy();

  const size = async (f) => (await stat(join(out, f))).size;
  const packages = (await readFile(join(guest, "packages.txt"), "utf8")).split("\n").filter((l) => / - /.test(l))
    .map((l) => l.split(" - ")[0]);
  const manifest = {
    unkernel: ukVersion, sdk: `${sdk}/web.mjs`, builtAt: new Date().toISOString(),
    sizes: { "linux.erofs": await size("linux.erofs"), "unkernel.wasm": await size(`${sdk}/unkernel.wasm`) },
    bootMs, packages,
  };
  await writeFile(join(out, "manifest.json"), JSON.stringify(manifest, null, 2) + "\n");
  // L'empreinte de chaque fichier, dossier par dossier (le ?v= de la page).
  for (const dir of [out, join(out, sdk)]) {
    const versions = {};
    for (const f of (await readdir(dir, { withFileTypes: true })).filter((e) => e.isFile()).map((e) => e.name).sort()) {
      if (f !== "versions.json") versions[f] = createHash("sha256").update(await readFile(join(dir, f))).digest("hex").slice(0, 12);
    }
    await writeFile(join(dir, "versions.json"), JSON.stringify(versions, null, 2) + "\n");
  }
  console.log(`VM Linux → ${out} : démarrage ${bootMs} ms, image ${(manifest.sizes["linux.erofs"] / 1e6).toFixed(1)} Mo, `
    + `${packages.length} paquets`);
}

if (args.length !== 2) fail("usage : node ../linux/image.mjs <invité> <sortie>   (depuis proxy/wasm)");
await vendor(args[0], args[1]);
process.exit(0);
