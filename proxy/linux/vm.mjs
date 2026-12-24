// Le PILOTE de la VM Linux (unkernel) : le même module au build
// (image.mjs, sous Node, qui vérifie l'image) et dans la page (le Worker
// worker.mjs), servi sous vendor/linux/vm.js.
//
// unkernel : le noyau Linux compilé en WebAssembly, les programmes de
// l'invité (aarch64) émulés par kwemu. L'appelant donne le noyau, l'image
// du système, les disques et le réseau (le SDK les décrit) ; le pilote
// mène l'invité : les scripts du modèle par exec() du SDK (un programme
// sur des tubes, par vsock), le terminal de l'utilisateur par un bash sur
// un pty (spawn). Chaque conversation a son dossier ; /work y mène.
//
//   createVM(UK, {kernel, distro, disks, net, memoryMiB, tz})
//                                      UK : le module unkernel ; `tz` : le
//                                      fuseau des scripts et du terminal
//   vm.ready()                         l'invité répond
//   vm.open(dossier, {cols, rows, ephemeral})
//                                      /work → ce dossier ; un terminal neuf
//                                      (`ephemeral` : sans historique gardé)
//   vm.exec(script, {timeout, inputs, out, mark})
//                                      → {log, exitCode, outputs}
//   vm.readFiles(chemin, {maxFiles, maxSize})
//                                      un fichier, ou les fichiers d'un dossier
//                                      (récursif, cachés exclus) → [{name, bytes}]
//   vm.list(dossier, max)              ses fichiers (récursif, cachés exclus)
//                                      → {files: [{path, size, at}], more}
//   vm.read(chemin, {maxFiles, maxSize})
//                                      comme readFiles, hors de la file
//   vm.writeFile(chemin, octets)       un fichier, ses dossiers créés
//   vm.archive(), vm.restore(octets)   /work en tar.gz, et son contraire
//   vm.empty(dossier), vm.remove(chemins)
//   vm.folder(fichiers)                le dossier ouvert de la conversation, lu
//                                      sous /folder : chemin → File, ou
//                                      FileSystemFileHandle (relu à chaque
//                                      ouverture) ; une Map vide : plus rien
//
// Tout ce qui touche /work passe par une FILE : un appel à la fois, et
// open() attend son tour — un script ne change pas de dossier en route.
//   vm.ports()                         les ports où un serveur écoute → {ports}
//   vm.http(port, chemin, {method, headers, body})
//                                      une requête à ce serveur, hors de la
//                                      file → {status, port, path, headers, body}
//   vm.onConsole(fn), vm.type(octets)  le terminal de l'utilisateur
//   vm.onNote(fn)                      un incident à montrer (terminal perdu)
//   vm.resize(cols, rows), vm.redraw()
//   vm.typeExec(ligne, {timeout})      une commande TAPÉE dans ce terminal,
//                                      sous les yeux de l'utilisateur
//                                      → {log, exitCode} | {busy} | {running, log}
//   vm.sync(), vm.destroy()

const BASHRC = "/etc/vm-bashrc";     // guest/bashrc, posé dans l'image par tree.mjs
const ROOT = { user: "root" };
const FOLDER = "/folder";            // le dossier ouvert, en lecture seule
const BOOT_MS = 120_000;             // le démarrage de l'invité, au plus
const PROMPT_MS = 20_000;            // la première invite d'un terminal neuf, au plus
const SYNC_MS = 20_000;              // les écritures jusqu'au disque, au plus
const HTTP_S = 30;                   // la réponse d'un serveur de l'invité, au plus
const MAX_HTTP = 20_000_000;         // octets de cette réponse
const MAX_CAPTURE = 2_000_000;       // caractères gardés d'une commande tapée

// Un nom pour sh, entre apostrophes.
export const quote = (s) => "'" + String(s).replace(/'/g, "'\\''") + "'";
const nonce = () => Array.from(crypto.getRandomValues(new Uint8Array(8)), (b) => b.toString(36)).join("").slice(0, 12);
const text = (b) => new TextDecoder().decode(b).trim();

// Une requête à un serveur de l'invité : les arguments de curl, dont toute
// connexion va à localhost, même par une redirection. Des cookies, ne sont
// repris que ceux que la requête a changés : deux requêtes simultanées
// gardent chacune les siens. Sur stderr : statut, adresse atteinte et
// en-têtes.
const CURL = `j=/run/preview-cookies; t=$(mktemp "$j.XXXXXX"); trap 'rm -f "$t"*' EXIT; touch "$j" "$t.n"; cp "$j" "$t"
curl -sSg --follow --compressed --connect-to ::localhost: --max-time ${HTTP_S} --max-filesize ${MAX_HTTP} -b "$t" -c "$t.n" \
  -w '%{stderr}\n%{http_code} %{url_effective}\n%{header_json}' "$@"; c=$?
[ ! -s "$t.n" ] || { flock 9; awk -F'\t' '{ k = $1 FS $3 FS $6 }
  f == 1 { was[k] = $0; next } f == 2 { now[k] = $0; next } was[k] == now[k]
  END { for (k in now) if (now[k] != was[k]) print now[k] }' f=1 "$t" f=2 "$t.n" f=3 "$j" > "$t.j" && mv "$t.j" "$j"; } 9> "$j.lock"
exit $c`;
const HEADER = /^[!#$%&'*+.^_\x60|~0-9A-Za-z-]+$/;
// Ceux que curl pose lui-même.
const OWN_HEADERS = /^(host|content-length|connection|cookie|accept-encoding|expect)$/i;

export async function createVM(UK, { kernel, distro, disks = [], net, memoryMiB, tz }) {
  const k = await UK.createKernel({ kernel, distro, disks, ...(net ? { net } : {}), ...(memoryMiB ? { memoryMiB } : {}) });
  return new VM(k, tz ? { TZ: tz } : {}, new Folder(UK.FsError));
}

// Le dossier ouvert par l'utilisateur, tel que le SDK le monte (Fs) : les
// fichiers que la page connaît, et eux seuls.
class Folder {
  constructor(FsError) {
    this.FsError = FsError;
    this.generation = 0;             // un autre dossier : le contenu de l'ancien, en cache, ne sert plus
    this.set(new Map());
  }
  set(files) {
    this.generation = (this.generation + 1) % 1000;
    this.files = files;
    this.dirs = new Map([["", new Map()]]);
    for (const path of files.keys()) {
      let dir = "";
      for (const [i, name] of path.split("/").entries()) {
        const here = dir ? `${dir}/${name}` : name;
        const last = i === path.split("/").length - 1;
        this.dirs.get(dir).set(name, last ? "file" : "dir");
        if (!last && !this.dirs.has(here)) this.dirs.set(here, new Map());
        dir = here;
      }
    }
  }
  async file(path) {
    const f = this.files.get(path);
    if (!f) throw new this.FsError(this.dirs.has(path) ? "EISDIR" : "ENOENT");
    if (!f.getFile) return f;
    return f.getFile().catch(() => { throw new this.FsError("ENOENT"); });   // effacé, ou accès repris
  }
  async getattr(path) {
    const p = path.replace(/^\/+/, "");
    if (this.dirs.has(p)) return { type: "dir", mode: 0o755, version: this.generation };
    const f = await this.file(p);
    return { type: "file", mode: 0o644, size: f.size, mtimeMs: f.lastModified,
             version: f.lastModified * 1000 + this.generation };
  }
  readdir(path) {
    const dir = this.dirs.get(path.replace(/^\/+/, ""));
    if (!dir) throw new this.FsError("ENOTDIR");
    return [...dir].map(([name, type]) => ({ name, type }));
  }
  async open(path) {
    const f = await this.file(path.replace(/^\/+/, ""));
    return { read: async (offset, length) => new Uint8Array(await f.slice(offset, offset + length).arrayBuffer()) };
  }
}

// Le terminal de l'utilisateur, suivi : son bash émet des séquences
// OSC 633 que le terminal n'affiche pas (guest/bashrc, comme l'intégration
// shell de VS Code) — « C » quand une commande part (PS0), « D;<code> »
// quand l'invite revient (PROMPT_COMMAND). Libre = à l'invite, et rien de
// tapé depuis par l'utilisateur.
const OSC = /\x1b\]633;([CD])(?:;(\d+))?\x07/g;
class Console {
  constructor() {
    this.text = "";                  // les octets reçus (latin1), depuis le dernier repère
    this.busy = true;                // pas libre avant sa première invite
    this.dirty = false;              // l'utilisateur a tapé depuis l'invite
    this.capture = null;             // une commande tapée par typeExec, attendue
    this.prompted = new Promise((resolve) => { this.onPrompt = resolve; });
  }
  feed(bytes) {
    let s = "";
    for (let i = 0; i < bytes.length; i += 8192) s += String.fromCharCode(...bytes.subarray(i, i + 8192));
    this.text += s;
    const c = this.capture;
    if (c && c.started && this.text.length - c.from > MAX_CAPTURE) {
      this.text = this.text.slice(-MAX_CAPTURE);
      c.from = 0;
    }
    if (bytes.includes(7)) this.scan();
    else if (!c && this.text.length > 4096) this.text = this.text.slice(-64);
  }
  scan() {
    OSC.lastIndex = 0;
    let m, end = 0;
    while ((m = OSC.exec(this.text))) {
      const c = this.capture;
      if (m[1] === "C") {
        this.busy = true;
        if (c && !c.started) { c.started = true; c.from = m.index + m[0].length; }
      } else {
        this.busy = false;
        this.dirty = false;
        this.onPrompt();
        // Sans « C » : une ligne sans commande (vide, un commentaire) ; bash
        // n'émet pas PS0, l'invite revient seule.
        if (c) {
          this.capture = null;
          c.resolve({ text: c.started ? this.text.slice(c.from, m.index) : "", exitCode: Number(m[2] || 0) });
        }
      }
      end = m.index + m[0].length;
    }
    const c = this.capture;
    const keep = c && c.started ? c.from : end;
    if (keep) { this.text = this.text.slice(keep); if (c && c.started) c.from = 0; }
  }
  // Le shell s'est terminé (un `exit` tapé) : la commande attendue aussi.
  end(exitCode) {
    this.onPrompt();                 // plus d'invite à attendre
    const c = this.capture;
    this.capture = null;
    if (c) c.resolve({ text: c.started ? this.text.slice(c.from) : "", exitCode });
  }
  idle() { return !this.busy && !this.dirty && !this.capture; }
}

// Ce qu'affiche un terminal → du texte : séquences d'échappement retirées,
// retours chariot normalisés.
function plain(latin1) {
  const bytes = Uint8Array.from(latin1, (c) => c.charCodeAt(0));
  return new TextDecoder().decode(bytes)
    .replace(/\x1b\][^\x07\x1b]*(\x07|\x1b\\)/g, "")
    .replace(/\x1b\[[0-?]*[ -/]*[@-~]/g, "").replace(/\x1b[@-Z\\-_]/g, "")
    .replace(/\r+\n/g, "\n").replace(/^\n/, "").replace(/[^\n]*\r(?!\n)/g, "");
}

class VM {
  constructor(kernel, env, shared) {
    this.kernel = kernel;
    this.shared = shared;            // Folder
    this.mounted = null;
    this.env = env;                  // les variables des scripts et du terminal
    this.console = new Console();
    this.listeners = [];
    this.notes = [];
    this.pty = null;
    this.dir = "";
    this.ephemeral = false;
    this.size = { cols: 80, rows: 24 };
    this.queue = Promise.resolve();
  }

  // `fn` à son tour dans la file.
  serial(fn) {
    const run = this.queue.then(fn);
    this.queue = run.catch(() => {});
    return run;
  }
  // Un programme de la file qui doit réussir : sa sortie, ou une Error.
  async must(script, input) {
    const r = await this.sh(script, { input });
    if (r.exitCode) throw new Error(text(r.stderr) || `code ${r.exitCode}`);
    return r.stdout;
  }

  // Un programme de l'invité, en root, hors de /work : {stdout, stderr,
  // exitCode} en octets.
  async sh(script, { args = [], input, ms = 300_000, maxBuffer = 256e6 } = {}) {
    const r = await this.kernel.exec("sh", ["-c", script, "sh", ...args], { ...ROOT, cwd: "/", input, encoding: "buffer", maxBuffer,
                                                            timeout: BOOT_MS, signal: AbortSignal.timeout(ms) });
    return { stdout: r.stdout, stderr: r.stderr, exitCode: r.exitCode ?? 128 + (r.signal || 9) };
  }

  // /work → le dossier de la conversation, et /out → /work/out ; refait à
  // chaque appel (l'utilisateur a pu les effacer).
  links() {
    const d = quote(this.dir);
    return `mkdir -p ${d}/out && { [ "$(readlink /work)" = ${d} ] || { rm -rf /work && ln -s ${d} /work; }; } `
      + `&& { [ "$(readlink /out)" = /work/out ] || { rm -rf /out && ln -s /work/out /out; }; }`;
  }

  // L'invité répond (le serveur de sessions attendu BOOT_MS au plus).
  async ready() {
    const r = await this.sh("true", { ms: BOOT_MS });
    if (r.exitCode) throw new Error(`la VM ne démarre pas : ${text(r.stderr)}`);
  }

  // /work → `dir` ; un terminal neuf, dans /work.
  open(dir, { cols, rows, ephemeral = false } = {}) {
    return this.serial(async () => {
      if (cols && rows) this.size = { cols, rows };
      this.dir = dir;
      this.ephemeral = ephemeral;
      await this.must(this.links());
      const old = this.pty;
      this.pty = null;
      if (old) await old.close().catch(() => {});
      await this.terminal();
    });
  }

  // Le terminal relancé après un `exit` : dans la file, s'il est toujours le
  // sien (ni open() ni destroy() entre-temps).
  respawn(pty) {
    return this.serial(async () => {
      if (this.pty !== pty || this.dead) return;
      this.pty = null;
      await this.must(this.links());
      await this.terminal();
    }).catch((e) => { for (const fn of this.notes) fn(`terminal perdu : ${e.message}`); });
  }

  // Un bash interactif sur un pty, rendu à sa première invite ; relancé
  // s'il se termine (`exit`).
  async terminal() {
    // PWD : bash montre /work, pas le dossier où il mène ; une conversation
    // éphémère (incognito) ne laisse pas d'historique.
    const env = { ...this.env, PWD: "/work", ...(this.ephemeral ? { HISTFILE: "/dev/null" } : {}) };
    const pty = await this.kernel.spawn("bash", ["--rcfile", BASHRC, "-i"], { ...ROOT, cwd: "/work", env, ...this.size });
    this.pty = pty;
    const con = this.console = new Console();
    (async () => {
      const reader = pty.output.getReader();
      for (;;) {
        const { value, done } = await reader.read().catch(() => ({ done: true, value: undefined }));
        if (done) break;
        con.feed(value);
        for (const fn of this.listeners) fn(value);
      }
      const end = await pty.ended.catch(() => null);
      con.end(end && end.type === "exit" ? end.code : 1);
      this.respawn(pty);
    })();
    let timer;
    await Promise.race([con.prompted, new Promise((r) => { timer = setTimeout(r, PROMPT_MS); })]);
    clearTimeout(timer);
  }

  /**
   * Un script bash, dans /work, sans entrée, tué après `timeout` secondes
   * (code 137). `inputs` ([{name, bytes}]) : posés sous /work avant, à leur
   * chemin. `out` : les fichiers qu'il a écrits sous /out pendant l'appel
   * sont rendus ({name, bytes}) — ils y RESTENT : /out est /work/out.
   * Un appel à la fois (les suivants attendent).
   *
   * `mark` : pour un script tapé dans le terminal (typeExec), l'appel est
   * en deux temps — un exec qui pose le repère `mark` (sans `out`), puis,
   * après la commande, un exec qui rend /out depuis ce repère (`out`).
   */
  exec(script, { timeout = 60, inputs = [], out = false, mark = "" } = {}) {
    return this.serial(() => this.run(script, timeout, inputs, out, mark));
  }

  async run(script, timeout, inputs, out, mark) {
    const id = nonce();
    const since = `/tmp/.vm-mark-${(mark || id).replace(/[^a-z0-9]/g, "")}`;
    const tmp = `/tmp/.vm-${id}`;
    // Le relevé de /out : chaque fichier, sa date (à la nanoseconde) et sa taille.
    const listing = "(cd /work/out && find . -type f -exec stat -c '%y|%s|%n' {} + 2>/dev/null)";
    await this.must(this.links()).catch((e) => { throw new Error(`/work : ${e.message}`); });
    for (const f of inputs) {
      await this.put(`/work/${f.name}`, f.bytes).catch((e) => { throw new Error(`« ${f.name} » : ${e.message}`); });
    }
    await this.must(`cat > ${tmp}.sh`, script);
    // Le relevé n'est posé que s'il sert : un appel avec `out`, ou le repère
    // d'un script tapé (« # » : une ligne témoin — un relevé vide ferait tout
    // filtrer à `grep -f`).
    const lines = [...((out && !mark) || (mark && !out) ? [`{ echo '#'; ${listing}; } > ${since}`] : []), "cd /work",
      // Les erreurs du script vont à la sortie ; l'avis « Killed » de ce bash-ci, nulle part.
      `{ timeout -s KILL ${Math.max(1, Math.round(timeout))} bash ${tmp}.sh </dev/null 2>&1; } 2>/dev/null`,
      "rc=$?", `rm -f ${tmp}.sh`];
    if (out) {
      // Les fichiers de /out neufs ou changés depuis le relevé : rendus, et gardés.
      lines.push(`touch ${since}; ${listing} | grep -vxF -f ${since} | sed 's/^[^|]*|[^|]*|//' > ${since}.new; `
        + `[ -s ${since}.new ] && (cd /work/out && tar -cf ${tmp}.tar -T ${since}.new); rm -f ${since} ${since}.new`);
    }
    lines.push("exit $rc");
    // Une marge : les fichiers fournis et /out passent hors délai.
    const r = await this.kernel.exec("bash", ["-c", lines.join("\n")], { ...ROOT, cwd: "/", env: this.env, encoding: "buffer",
      maxBuffer: 160e6, signal: AbortSignal.timeout((timeout + 120) * 1000) });
    let outputs = [];
    if (out) {
      const t = await this.sh(`[ -f ${tmp}.tar ] && cat ${tmp}.tar; rm -f ${tmp}.tar`);
      outputs = t.stdout.length ? untar(t.stdout) : [];
    }
    return { log: r.stdout, exitCode: r.exitCode ?? 128 + (r.signal || 9), outputs };
  }

  /**
   * Un fichier (chemin absolu), ou les fichiers d'un dossier — récursif,
   * fichiers et dossiers cachés de ce dossier exclus, `maxFiles` au plus,
   * de moins de `maxSize` octets — en une archive tar ; noms absolus.
   * Lève une Error si le chemin n'existe pas.
   */
  readFiles(path, limits) {
    return this.serial(async () => {
      await this.must(this.links());
      return this.read(path, limits);
    });
  }
  async read(path, { maxFiles = 500, maxSize = 1_000_000 } = {}) {
    const q = quote(path);
    const r = await this.sh(`[ -e ${q} ] || { printf '« %s » n’existe pas' ${q} >&2; exit 2; }; `
      + `[ ! -f ${q} ] || [ "$(stat -Lc %s ${q})" -le ${maxSize} ] || { printf '« %s » : plus de ${maxSize} octets' ${q} >&2; exit 2; }; `
      + `if [ -f ${q} ]; then tar -chf - ${q}; else find -H ${q} -mindepth 1 -name '.*' -prune -o -type f `
      + `-size -${Math.ceil(maxSize / 1024)}k -print | sort | head -${maxFiles} | tar -cf - -T -; fi 2>/dev/null`, { ms: 120_000 });
    if (r.exitCode === 2) throw new Error(text(r.stderr));
    return untar(r.stdout).map((f) => ({ name: "/" + f.name.replace(/^\/+/, ""), bytes: f.bytes }));
  }

  // Les fichiers d'un dossier (récursif, cachés exclus), sans leur contenu,
  // `max` au plus. Hors de la file : un script peut tourner. Séparés par des
  // octets nuls : un nom peut porter un retour à la ligne.
  async list(dir, max = 1000) {
    const found = await this.must(`cd ${quote(dir)} && find . -mindepth 1 -name '.*' -prune -o -type f `
      + `-printf '%s %Ts %P\\0' | sort -z -k 3 | head -z -n ${max + 1}`);
    const files = new TextDecoder().decode(found).split("\0").slice(0, -1).map((line) => {
      const [, size, at, path] = /^(\d+) (-?\d+) (.*)$/s.exec(line);
      return { path, size: +size, at: +at };
    });
    return { files: files.slice(0, max), more: files.length > max };
  }

  // Les octets d'un fichier (dossiers créés ; un fichier existant garde ses droits).
  put(path, bytes) {
    const q = quote(path);
    return this.must(`${this.links()} && mkdir -p "$(dirname ${q})" && cat > ${q}`, bytes);
  }
  writeFile(path, bytes) { return this.serial(() => this.put(path, bytes)); }

  // /work en tar.gz ; et une archive de ce genre dépliée dans /work.
  archive() { return this.serial(() => this.must(`${this.links()} && cd /work && tar -czf - .`)); }
  restore(bytes) { return this.serial(() => this.must(`${this.links()} && cd /work && tar -xzf -`, bytes)); }

  // Monté au premier dossier, puis gardé : en changer, ou le fermer, change
  // ses fichiers (un terminal placé dedans ne gêne pas).
  folder(files) {
    return this.serial(async () => {
      this.shared.set(files);
      // L'invité garde noms et tailles une seconde : qu'il les redemande.
      if (this.mounted?.mounted) await this.sh("echo 3 > /proc/sys/vm/drop_caches");
      else if (files.size) this.mounted = await this.kernel.mount(FOLDER, this.shared, { readOnly: true });
    });
  }

  // Vider un dossier ; effacer des chemins.
  empty(dir) { return this.serial(() => this.must(`[ ! -d ${quote(dir)} ] || find ${quote(dir)} -mindepth 1 -delete`)); }
  remove(paths) { return this.serial(() => this.must(`rm -rf ${paths.map(quote).join(" ")}`)); }

  // Le terminal de l'utilisateur : ce qu'il affiche et ce qu'il y tape.
  onConsole(fn) { this.listeners.push(fn); }
  onNote(fn) { this.notes.push(fn); }
  type(bytes) {
    // Une ligne entamée (pas un simple Entrée) : le terminal n'est plus libre.
    if (bytes.some((b) => b !== 13 && b !== 10)) this.console.dirty = true;
    if (this.pty) this.pty.write(bytes).catch(() => {});
  }
  resize(cols, rows) {
    this.size = { cols: Math.max(2, cols | 0), rows: Math.max(2, rows | 0) };
    if (this.pty) this.pty.resize(this.size.cols, this.size.rows);
  }

  // Réafficher l'invite (Ctrl-L), sans compter comme une frappe.
  redraw() { if (this.pty) this.pty.write(new Uint8Array([12])).catch(() => {}); }

  /**
   * Une commande (une ligne, ou un bloc `( … )` de plusieurs lignes),
   * TAPÉE dans le terminal de l'utilisateur, qui la voit partir et
   * s'exécuter. Rend {busy: true} si le terminal n'est
   * pas libre (une commande en cours, une ligne entamée) : rien n'est
   * tapé. Après `timeout` secondes, la commande continue dans le terminal
   * (un serveur, un programme interactif) : {running: true, log}.
   */
  typeExec(line, { timeout = 60 } = {}) {
    return this.serial(() => this.type1(line, timeout));
  }

  async type1(line, timeout) {
    const con = this.console, pty = this.pty;
    if (!pty || !con.idle()) return { busy: true };
    const done = new Promise((resolve) => { con.capture = { started: false, from: 0, resolve }; });
    try {
      // Tapée vite, mais visiblement : par petits morceaux.
      const bytes = new TextEncoder().encode(line);
      const step = Math.max(2, Math.ceil(bytes.length / 60));
      for (let i = 0; i < bytes.length; i += step) {
        await pty.write(bytes.subarray(i, i + step));
        await new Promise((r) => setTimeout(r, 12));
      }
      await pty.write(new Uint8Array([13]));
    } catch (e) {
      if (con.capture) con.capture = null;   // le terminal reste libre
      throw e;
    }
    let timer;
    const late = new Promise((r) => { timer = setTimeout(() => r(null), timeout * 1000); });
    const got = await Promise.race([done, late]);
    clearTimeout(timer);
    const enc = new TextEncoder();
    if (got) return { log: enc.encode(plain(got.text)), exitCode: got.exitCode };
    // Toujours en cours : laissée à l'utilisateur ; ce qu'elle a affiché jusque-là.
    const c = con.capture;
    con.capture = null;
    return { running: true, log: enc.encode(plain(c && c.started ? con.text.slice(c.from) : "")) };
  }

  // Les ports TCP où un serveur de l'invité écoute.
  async ports() {
    const lines = text(await this.must("netstat -ltn")).matchAll(/^tcp\S*\s+\d+\s+\d+\s+\S+:(\d+)\s/gm);
    return { ports: [...new Set([...lines].map((m) => +m[1]))].sort((a, b) => a - b) };
  }

  // Une requête à un serveur de l'invité, réseau coupé compris, hors de la
  // file : une commande peut tourner. Par le curl de l'invité, qui suit les
  // redirections et tient les cookies ; de kernel.fetch(), un navigateur
  // retirerait les Set-Cookie. `port`, `path` : ceux de la page atteinte.
  async http(port, path, { method = "GET", headers = [], body = null } = {}) {
    const args = [["expect", ""], ["content-type", ""], ...headers].filter(([n], i) => i < 2 || (HEADER.test(n) && !OWN_HEADERS.test(n)))
      .flatMap(([n, v]) => ["-H", `${n}: ${String(v).replace(/[\r\n]+/g, " ")}`]);
    if (!HEADER.test(method)) throw new Error(`méthode « ${method} »`);
    const input = body instanceof ArrayBuffer ? new Uint8Array(body)
      : ArrayBuffer.isView(body) ? new Uint8Array(body.buffer, body.byteOffset, body.byteLength) : undefined;
    if (method === "HEAD") args.push("-I", "-o", "/dev/null");
    else if (method !== "GET") args.push("--data-binary", "@-", ...(method === "POST" ? [] : ["-X", method]));
    const r = await this.sh(CURL, { args: [...args, "--", `http://localhost:${+port}/${String(path).replace(/^\/+/, "")}`], input,
                                    ms: (HTTP_S + 5) * 1000 });
    const end = text(r.stderr), at = end.match(/^(\d{3}) (\S+)\n(\{[^]*)$/m);
    if (r.exitCode || !at) throw new Error(end.split("\n")[0].replace(/^curl: \(\d+\) /, "") || `curl : code ${r.exitCode}`);
    return { status: +at[1], port: +new URL(at[2]).port || 80, path: at[2].replace(/^\w+:\/\/[^/?#]+/, "") || "/", body: r.stdout,
             headers: Object.entries(JSON.parse(at[3])).flatMap(([n, all]) => all.map((v) => [n, v])) };
  }

  // Les écritures de l'invité, jusqu'au disque (IndexedDB dans la page) : la
  // machine peut s'arrêter dès qu'il rend la main. Pas kernel.sync(), qui
  // n'attend que la première vidange, avant que le système de fichiers ait
  // validé le tout.
  async sync() {
    const r = await this.sh("sync", { ms: SYNC_MS });
    if (r.exitCode) throw new Error(text(r.stderr) || `sync : code ${r.exitCode}`);
  }

  destroy() {
    this.dead = true;
    this.kernel.stop();
  }
}

// Une archive tar → [{name, bytes}], fichiers seuls ; les noms longs du
// tar de busybox (en-tête GNU « L ») compris.
export function untar(buf) {
  const out = [];
  const dec = new TextDecoder();
  const str = (o, n) => dec.decode(buf.subarray(o, o + n)).replace(/\0.*$/s, "");
  let long = "";
  for (let o = 0; o + 512 <= buf.length;) {
    const name = str(o, 100);
    if (!name) break;
    const size = parseInt(str(o + 124, 12).trim() || "0", 8);
    const type = String.fromCharCode(buf[o + 156] || 48);
    const prefix = str(o + 345, 155);
    const data = buf.subarray(o + 512, o + 512 + size);
    if (type === "L") long = dec.decode(data).replace(/\0.*$/s, "");
    else {
      const path = long || (prefix ? prefix + "/" : "") + name;
      if (type === "0") out.push({ name: path.replace(/^\.\//, ""), bytes: data.slice() });
      long = "";
    }
    o += 512 + Math.ceil(size / 512) * 512;
  }
  return out;
}
