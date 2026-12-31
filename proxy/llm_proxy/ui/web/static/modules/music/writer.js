// @ts-check
/*
  Une partition écrite par un modèle de conversation, pour le modèle de
  musique (ScoreDialog.vue). write(demande, options) : la consigne, la
  réponse du modèle, puis le contrôle du proxy (/ui/music/score) ; ce qui
  ne se corrige pas tout seul est renvoyé au modèle, TRIES fois en tout.
*/
import { ask } from "../../chat/ask.js";
import { call } from "../../lib/http.js";

const TRIES = 3;

const RULES = `You write scores for YuE2, a music model that plays an ABC score. Reply with the score only, in one \`\`\`abc code block.

Format, with no exception:
- Header: X:1, T: (empty), M:, L:1/16, Q:1/4=<bpm>, the two V: lines exactly as in the example, K:.
- Two voices, Vocal and Ins. One note at a time in each: no [CEG], no tuplets, no > or < rhythm, no repeats, no grace notes, no ornaments, no w: lines, no blank line.
- The music alternates "V: Vocal" and "V: Ins" groups of 4 bars (fewer at the end of a section). Both voices have the same number of bars in each group.
- Every bar lasts exactly the meter: in 4/4 with L:1/16, the lengths of a bar add up to 16. Count every bar before you answer.
- A bar of silence is Z; Z2 to Z4 are 2 to 4 bars of silence.
- Chord symbols ("Am") go on the Vocal voice only, at least one per bar.
- A line "% name" opens a section. Names: intro, verse, pre-chorus, chorus, bridge, interlude, outro.
- Melodies stay between A, and c\'\'. Vary the rhythm, repeat the hook, and end on the tonic.`;

const SUNG = `The song is sung: the sung melody is on Vocal, about one note per syllable, one or two bars per line of lyrics, with rests to breathe. Sections follow the lyrics. Ins plays the intro, short answers between the sung lines, and the outro; it rests elsewhere.

Example of the format:
\`\`\`abc
X:1
T:
M:4/4
L:1/16
Q:1/4=96
V: Vocal clef=treble name="Vocal Melody" snm="Vocal"
V: Ins clef=treble name="Ins Melody" snm="Inst."
K:Am
% intro
V: Vocal
"Am"z16|"F"z16|
V: Ins
A4c4e4c4|f4e4c4A4|
% verse
V: Vocal
"Am"z4A2B2c4B2A2|"F"c6A2F4z4|"C"z4G2A2c4d2c2|"G"B6A2G4z4|
V: Ins
Z|z12c2d2|Z|z12B2d2|
\`\`\``;

const PLAYED = `The piece is instrumental: the whole melody is on Ins. Vocal never has a note, only chord symbols and rests.

Example of the format:
\`\`\`abc
X:1
T:
M:4/4
L:1/16
Q:1/4=96
V: Vocal clef=treble name="Vocal Melody" snm="Vocal"
V: Ins clef=treble name="Ins Melody" snm="Inst."
K:Am
% intro
V: Vocal
"Am"z16|"F"z8"G"z8|
V: Ins
A4c4e4c4|f4e4d4B4|
% verse
V: Vocal
"Am"z16|"F"z16|"C"z16|"G"z16|
V: Ins
A2B2c4B2A2e4|c6A2F4z4|G2A2c4d2c2g4|B6A2G4z4|
\`\`\``;

/** @typedef {{style: string, lyrics: string, sung: boolean, wish: string, score: string}} Brief */

/** La demande au modèle ; `score` : la partition à retoucher.
 * @param {Brief} brief */
export function messages({ style, lyrics, sung, wish, score }) {
  return [
    { role: "system", content: `${RULES}\n\n${sung ? SUNG : PLAYED}` },
    { role: "user", content: [
      style.trim() && `Style: ${style.trim()}`,
      sung && lyrics.trim() && `Lyrics:\n${lyrics.trim()}`,
      score.trim() && `Current score, to change as requested and to return whole:\n\`\`\`abc\n${score.trim()}\n\`\`\``,
      wish.trim() && `Request: ${wish.trim()}`,
      "Write the score.",
    ].filter(Boolean).join("\n\n") },
  ];
}

/** La partition d'une réponse : son dernier bloc de code qui en porte une,
 * sinon le texte à partir de « X: ». @param {string} content */
export function scoreOf(content) {
  const blocks = [...content.matchAll(/```[^\n]*\n([\s\S]*?)```/g)].map((m) => m[1]);
  const text = blocks.reverse().find((b) => /^K:/m.test(b)) ?? (/^X:[\s\S]*/m.exec(content) || [""])[0];
  return text.replace(/```[\s\S]*$/, "").trim();
}

/** @param {{line: number | null, text: string}} p */
export const problemText = (p) => (p.line ? `ligne ${p.line} : ` : "") + p.text;

/**
 * Rend la partition : au format si le contrôle passe, sinon la dernière
 * reçue, telle quelle.
 * @param {Brief} brief
 * @param {{model: string, signal?: AbortSignal, onState?: (text: string) => void}} options
 */
export async function write(brief, { model, signal, onState = () => {} }) {
  const list = messages(brief);
  let score = "";
  for (let n = 1; n <= TRIES; n++) {
    const said = n > 1 ? `correction ${n - 1} sur ${TRIES - 1}` : "écriture";
    onState(`${said}…`);
    // `live` : ce que stream.js remplit ; la page y suit l'avancée.
    const live = { reasoning: "", tools: [], sources: [], usage: null, error: "", text: "",
      get content() { return this.text; },
      set content(text) { this.text = text; onState(`${said}, ${text.length} caractères`); } };
    const finish = await ask({ model, messages: list }, live, { signal, incognito: true });
    if (live.error) throw new Error(live.error);
    if (finish === "length") throw new Error("réponse coupée à la limite de tokens du modèle");
    const got = scoreOf(live.content);
    if (!got) throw new Error("le modèle n'a pas rendu de partition");
    score = got;
    const r = await call("POST", "/ui/music/score", { score, sung: brief.sung }, { signal });
    if (r.score) return r.score;
    list.push({ role: "assistant", content: `\`\`\`abc\n${score}\n\`\`\`` },
      { role: "user", content: "The score is not playable. Fix these problems, change nothing else, and return the whole score:\n"
        + r.problems.filter((/** @type {any} */ p) => !p.fixable).map((/** @type {any} */ p) => `- ${problemText(p)}`).join("\n") });
  }
  return score;
}
