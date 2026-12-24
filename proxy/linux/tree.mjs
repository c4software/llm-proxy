// L'ARBORESCENCE du système de la VM Linux : l'Alpine d'unkernel (aarch64),
// démarrée sous Node avec le réseau de l'hôte, installe LINUX_PACKAGES
// dans une copie de sa racine (apk --root : les scripts des paquets
// tournent, c'est la même architecture — ce que fait le build d'unkernel
// pour ses propres ajouts), la nettoie, lui donne son identifiant d'image
// et l'exporte. Lancé par l'étape `linux-tree` de proxy/Dockerfile, depuis
// proxy/wasm, où unkernel est installé :
//
//   node ../linux/tree.mjs <sortie>    → <sortie>/tree.tar, packages.txt
//
// L'étape `linux-erofs` en fait linux.erofs (mkfs.erofs, zstd), qu'image.mjs
// vérifie : un fichier à part, retoucher la vérification ne retélécharge
// pas les paquets.
import { createHash } from "node:crypto";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const UK = await import(createRequire(join(process.cwd(), "/")).resolve("unkernel/node"));

// Des paquets Alpine aarch64 (docs/linux.md, « Ajouter des paquets »).
const PACKAGES = (process.env.LINUX_PACKAGES || "").trim().split(/\s+/).filter(Boolean);

function fail(message) {
  console.error(message);
  process.exit(1);
}

if (process.argv.length !== 3) fail("usage : node ../linux/tree.mjs <sortie>   (depuis proxy/wasm)");
if (!PACKAGES.length) fail("LINUX_PACKAGES est vide");
const out = resolve(process.argv[2]);
await mkdir(out, { recursive: true });
const kernel = await UK.createKernel({ distro: await UK.fetchDistro("alpine"), memoryMiB: 2048, net: UK.directBackend() });
const sh = async (script, input) => {
  const r = await kernel.exec("sh", ["-c", script], { user: "root", input, encoding: "buffer", maxBuffer: 1e9 });
  if (r.exitCode !== 0) fail(`invité : « ${script.slice(0, 80)}… » a échoué (${r.exitCode}) :\n${new TextDecoder().decode(r.stderr)}`);
  return r.stdout;
};
const N = "/mnt/new";
await sh(`mount -t tmpfs -o size=1500m tmpfs /mnt && mkdir ${N} && cp -a /run/kw-lower/kw/distro/. ${N}/`);
// Le dépôt community à côté de main (le seul qu'unkernel active) : pour
// ces paquets-ci, et pour les `apk add` faits ensuite dans la machine.
await sh(`r=${N}/etc/apk/repositories; grep -q '/community$' $r || { c=$(sed -n 's#/main$#/community#p' $r) && [ -n "$c" ] && echo "$c" >> $r; }`);
await sh(`apk --root ${N} add -q --no-cache ${PACKAGES.join(" ")}`);
// Sans pages de manuel, documentation, cache apk ni tests de Python.
await sh(`rm -rf ${N}/usr/share/man ${N}/usr/share/doc ${N}/usr/share/info ${N}/var/cache/apk/*; `
  + `for py in ${N}/usr/lib/python3.*; do [ -d "$py" ] && rm -rf "$py/test" "$py/idlelib" "$py/tkinter" `
  + `"$py/turtledemo" "$py/ensurepip" "$py/lib2to3" "$py/pydoc_data" "$py"/config-*; `
  + `find "$py/site-packages" -type d -name tests -prune -exec rm -rf {} +; done; true`);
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
process.exit(0);
