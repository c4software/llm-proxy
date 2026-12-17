// @ts-check
/*
  La PARTITION d'un morceau (ScoreDialog.vue) : le texte ABC que le modèle
  de musique écrit et rejoue, deux voix (chant, instrument) par groupes de
  mesures. Ici, ce qu'on en lit et ce qu'on y change, sans la dessiner.

    drawn(partition)          ce que la page donne à dessiner
    moved(partition, i, end, n)   la note écrite dans [i, end[, n degrés plus haut
    tempo(partition), withTempo(partition, bpm)
    sung(paroles)             une chanson, ou un instrumental
*/

const STEPS = "CDEFGAB";
// Un accord, un champ, un ornement ou un commentaire, à passer ; une note (altération, lettre, octave,
// durée, liaison) ; le reste, un signe à la fois.
const PARTS = /"[^"\n]*"|\[[A-Za-z]:[^\]\n]*\]|![^!\n]*!|\+[^+\n]*\+|\{[^}\n]*\}|%[^\n]*|(?<acc>\^\^|__|\^|_|=)?(?<letter>[A-Ga-g])(?<octave>[,']*)(?<length>[0-9/]*)(?<tie>-?)|[^\n]/g;
const TEMPO = /^Q:\s*1\/4=(\d+)/m;

/**
 * La partition telle qu'on la dessine, et pour chaque caractère (et la
 * fin) sa place dans la partition. Le modèle écrit « Z4 » face à quatre
 * mesures de l'autre voix : autant de silences d'une mesure, pour que les
 * deux voix restent alignées.
 * « % verse » devient le nom de la partie, et les voix sont nommées. Une
 * ligne vide, qui finirait le morceau pour abcjs, est passée.
 * @param {string} score
 */
export function drawn(score) {
  let text = "";
  /** @type {number[]} */
  const at = [];
  let last = 0;
  // Le silence d'une mesure, à l'unité (L:) et à la mesure (M:) en vigueur
  // à cet endroit.
  /** @param {number} i */
  const rest = (i) => {
    const before = score.slice(0, i);
    const unit = [...before.matchAll(/^L:\s*1\/(\d+)/gm)].at(-1);
    const m = [...before.matchAll(/^M:\s*(\d+)\/(\d+)/gm)].at(-1);
    return unit && m ? `z${Number(unit[1]) * Number(m[1]) / Number(m[2])}` : "Z";
  };
  /** @param {number} to */
  const copy = (to) => { for (let i = last; i < to; i++) at.push(i); text += score.slice(last, to); };
  for (const m of score.matchAll(/(?<![^\n])[ \t]*\n|^% *(\S.*)$|(?<=^|\|)Z(\d{0,2})(?=\|)|name="[^"\n]*"|snm="[^"\n]*"/gm)) {
    copy(m.index);
    const line = score.slice(score.lastIndexOf("\n", m.index) + 1, m.index);
    const by = m[0].endsWith("\n") ? "" : m[1] ? `P:${m[1]}` : m[2] !== undefined ? Array(Number(m[2]) || 1).fill(rest(m.index)).join("|")
      : `${m[0].slice(0, m[0].indexOf("="))}="${/^V: *Vocal/.test(line) ? "Chant" : "Instr."}"`;
    for (let i = 0; i < by.length; i++) at.push(m.index);
    text += by;
    last = m.index + m[0].length;
  }
  copy(score.length);
  at.push(score.length);
  return { text, at };
}

/** @param {string} letter @param {string} octave */
function degree(letter, octave) {
  const marks = [...octave].reduce((n, c) => n + (c === "'" ? 1 : -1), 0);
  return STEPS.indexOf(letter.toUpperCase()) + 7 * (marks + (letter >= "a" ? 1 : 0));
}

/** @param {number} n */
function written(n) {
  const octave = Math.floor(n / 7);
  const letter = STEPS[n - 7 * octave];
  return octave > 0 ? letter.toLowerCase() + "'".repeat(octave - 1) : letter + ",".repeat(-octave);
}

/**
 * Les notes, dans l'ordre ; `held` : liée à la note suivante de sa voix.
 * @param {string} score
 */
function notes(score) {
  const out = [];
  let voice = "", from = 0;
  for (const line of score.split("\n")) {
    const field = /^([A-Za-z]):(?![|:])\s*(\S*)/.exec(line);
    if (field?.[1] === "V") voice = field[2];
    if (!field && !line.startsWith("%")) {
      for (const m of line.matchAll(PARTS)) {
        const { letter, octave, length, tie } = m.groups || {};
        if (letter) out.push({ voice, start: from + m.index, end: from + m.index + m[0].length,
                               degree: degree(letter, octave), rest: length + tie, held: tie === "-" });
      }
    }
    from += line.length + 1;
  }
  return out;
}

/**
 * La partition, la note écrite dans [i, end[ (avec son accord éventuel)
 * montée de `steps` degrés (baissée s'il est négatif). Elle perd son
 * altération et prend celle en vigueur à sa place (tonalité, mesure). Une note tenue bouge d'un
 * bloc, d'une mesure à l'autre. Sans note à cet endroit : inchangée.
 * @param {string} score @param {number} i @param {number} end @param {number} steps
 */
export function moved(score, i, end, steps) {
  const all = notes(score);
  const hit = all.find((n) => n.start < end && n.end > i);
  if (!hit || !steps) return score;
  const voice = all.filter((n) => n.voice === hit.voice);
  let a = voice.indexOf(hit), b = a;
  while (a > 0 && voice[a - 1].held) a--;
  while (voice[b].held && b + 1 < voice.length) b++;
  for (const n of voice.slice(a, b + 1).reverse())
    score = score.slice(0, n.start) + written(n.degree + steps) + n.rest + score.slice(n.end);
  return score;
}

/** Des paroles à chanter, au-delà des balises. @param {string} lyrics */
export const sung = (lyrics) => !!lyrics.replace(/\[[^\]\n]*\]/g, "").trim();

/** Le tempo (noires par minute), ou null. @param {string} score */
export function tempo(score) {
  const m = TEMPO.exec(score);
  return m ? Number(m[1]) : null;
}

/** @param {string} score @param {number} bpm */
export const withTempo = (score, bpm) => score.replace(TEMPO, `Q:1/4=${bpm}`);
