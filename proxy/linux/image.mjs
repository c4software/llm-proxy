// L'IMAGE de la VM Linux, et ce que la page en charge (vendor/linux/).
// Lancé par les étapes `linux-tree` et `linux` de proxy/Dockerfile
// (proxy/linux/build.sh pour une machine de développement), depuis
// proxy/wasm, où unkernel est installé :
//
//   node ../linux/image.mjs tree <sortie>
//       L'arborescence du système : l'Alpine d'unkernel (aarch64), démarrée
//       sous Node avec le réseau de l'hôte, y installe LINUX_PACKAGES dans
//       une copie de sa racine (apk --root : les scripts des paquets
//       tournent, c'est la même architecture — ce que fait le build
//       d'unkernel pour ses propres ajouts), la nettoie, lui donne son
//       identifiant d'image et l'exporte → <sortie>/tree.tar, packages.txt.
//       L'étape `linux-erofs` en fait linux.erofs (mkfs.erofs, zstd).
//
//   node ../linux/image.mjs vendor <invité> <sortie>
//       <invité> : linux.erofs et packages.txt. L'image est démarrée par le
//       pilote (vm.mjs), sur un disque de données neuf, et vérifiée — un
//       script, un fichier fourni, /out, une commande tapée dans le
//       terminal, la file des appels, un fichier gardé d'un démarrage à
//       l'autre : une image cassée fait échouer le build, pas la page. <sortie> reçoit :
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
import { copyFile, mkdir, mkdtemp, readdir, readFile, rm, writeFile, stat } from "node:fs/promises";
import { tmpdir } from "node:os";
import { createRequire } from "node:module";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const [command, ...args] = process.argv.slice(2);
const require = createRequire(join(process.cwd(), "/"));
const ukDir = dirname(require.resolve("unkernel/package.json"));
const UK = await import(require.resolve("unkernel/node"));
const ukVersion = JSON.parse(await readFile(join(ukDir, "package.json"), "utf8")).version;

// Des paquets Alpine aarch64 ; chaque Mo pèse sur le téléchargement (docs/linux.md).
const PACKAGES = (process.env.LINUX_PACKAGES || "").trim().split(/\s+/).filter(Boolean);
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

async function tree(outArg) {
  if (!PACKAGES.length) fail("LINUX_PACKAGES est vide");
  const out = resolve(outArg);
  await mkdir(out, { recursive: true });
  const kernel = await UK.createKernel({ distro: await UK.fetchDistro("alpine"), memoryMiB: 2048, net: UK.directBackend() });
  const sh = async (script, input) => {
    const r = await kernel.exec("sh", ["-c", script], { user: "root", input, encoding: "buffer", maxBuffer: 1e9 });
    if (r.exitCode !== 0) fail(`invité : « ${script.slice(0, 80)}… » a échoué (${r.exitCode}) :\n${new TextDecoder().decode(r.stderr)}`);
    return r.stdout;
  };
  const N = "/mnt/new";
  await sh(`mount -t tmpfs -o size=1500m tmpfs /mnt && mkdir ${N} && cp -a /run/kw-lower/kw/distro/. ${N}/`);
  // Les dépôts de l'image d'unkernel : main, et community à la demande.
  await sh(`apk --root ${N} add -q --no-cache ${PACKAGES.join(" ")}`);
  // Sans pages de manuel, documentation, cache apk ni tests de Python.
  await sh(`rm -rf ${N}/usr/share/man ${N}/usr/share/doc ${N}/usr/share/info ${N}/var/cache/apk/*; `
    + `for py in ${N}/usr/lib/python3.*; do [ -d "$py" ] && rm -rf "$py/test" "$py/idlelib" "$py/tkinter" `
    + `"$py/turtledemo" "$py/ensurepip" "$py/lib2to3" "$py/pydoc_data" "$py"/config-*; done; true`);
  await sh(`cat > ${N}/etc/vm-bashrc`, await readFile(join(HERE, "guest/bashrc")));
  const packages = await sh(`apk --root ${N} info -vv 2>/dev/null | sort`);
  // L'identifiant de l'image : le disque de données note celui qu'il a vu
  // (docs/linux.md, « La machine »).
  const id = createHash("sha256").update(packages).update(await readFile(join(HERE, "guest/bashrc"))).digest("hex").slice(0, 16);
  await sh(`printf 'llm-proxy-alpine-%s\n' ${id} > ${N}/usr/lib/kw-image`);
  await writeFile(join(out, "packages.txt"), packages);
  await writeFile(join(out, "tree.tar"), await sh(`tar -C ${N} -cf - .`));
  kernel.stop();
  console.log(`arborescence → ${out}/tree.tar (${PACKAGES.length} paquets demandés)`);
}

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
  // l'image, un disque de données tiré du modèle du noyau.
  const kernel = await WebAssembly.compile(await readFile(join(out, sdk, "unkernel.wasm")));
  const work = await mkdtemp(join(tmpdir(), "linux-vm-"));
  await UK.createImageFromKwsparse(join(work, "data.img"), UK.bundledBoot(kernel).datadisk);
  const boot = async () => {
    const vm = await createVM(UK, { kernel, distro: join(out, "linux.erofs"), disks: [await UK.openDisk(join(work, "data.img"))],
                                    memoryMiB: MEMORY_MIB });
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
  const typed = await vm.typeExec("echo tape; false", { timeout: 30 });
  const shown = new TextDecoder().decode(typed.log || new Uint8Array(0));
  if (typed.exitCode !== 1 || !shown.includes("tape")) fail(`terminal : vérification échouée (${JSON.stringify(typed)})`);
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
  await vm.sync();
  vm.destroy();
  vm = await boot();
  const kept = await vm.exec("cat /work/out/r.txt", { timeout: 30 });
  if (new TextDecoder().decode(kept.log) !== "ok\n") fail("le disque de données n'a pas gardé /work d'un démarrage à l'autre");
  vm.destroy();
  await rm(work, { recursive: true, force: true });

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

if (command === "tree" && args.length === 1) await tree(args[0]);
else if (command === "vendor" && args.length === 2) await vendor(args[0], args[1]);
else fail("usage : node ../linux/image.mjs tree <sortie> | vendor <invité> <sortie>   (depuis proxy/wasm)");
process.exit(0);
