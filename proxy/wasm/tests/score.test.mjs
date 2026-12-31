// La partition d'un morceau (web/static/modules/music/score.js) : ce qu'on dessine,
// et ce qu'une note glissée ou un tempo y changent.
import { test } from "vitest";
import assert from "node:assert/strict";
import { drawn, moved, tempo, withTempo } from "../../llm_proxy/ui/web/static/modules/music/score.js";

// Au format de YuE2 : une note tenue d'un groupe à l'autre, entre deux
// groupes de l'autre voix.
const SCORE = `X:1
M:4/4
L:1/16
Q:1/4=70
V: Vocal clef=treble name="Vocal Melody" snm="Vocal"
V: Ins clef=treble name="Ins Melody" snm="Inst."
K:Bb
% verse
V: Vocal
"Bb"z4^F4B4c4|[K:C]B,8b8-|
V: Ins
Z2|
V: Vocal
"Gm"b8C8|z16|
V: Ins
b16|Z|
`;

test("drawn : silences dépliés, parties et voix nommées, chaque place retrouvée", () => {
  const { text, at } = drawn(SCORE);
  assert.ok(text.includes("\nP:verse\n") && text.includes("\nz16|z16|\n"), text);
  assert.ok(text.includes('V: Vocal clef=treble name="Chant" snm="Chant"'), text);
  assert.ok(text.includes('V: Ins clef=treble name="Instr." snm="Instr."'), text);
  assert.equal(at.length, text.length + 1);
  assert.equal(at.at(-1), SCORE.length);
  for (const bit of ["^F4", "[K:C]", "C8", "b16"])
    assert.equal(at[text.indexOf(bit)], SCORE.indexOf(bit), bit);
});

test("drawn : un silence dure la mesure en vigueur", () => {
  const { text } = drawn("M:4/4\nL:1/16\nV: Ins\nZ2|\nV: Ins\nM:3/4\nb12|Z|\n");
  assert.ok(text.includes("\nz16|z16|\n") && text.endsWith("\nb12|z12|\n"), text);
  assert.ok(drawn("M:2/4\nL:1/16\nL:1/8\nZ10|\n").text.endsWith("\n" + "z4|".repeat(10) + "\n"));
  assert.ok(drawn("V: Ins\nZ2|\n").text.endsWith("\nZ|Z|\n"));
});

test("drawn : une ligne vide est passée, les places suivent", () => {
  const score = "K:C\n\nV: Vocal\nC4|\n \n% verse\nD4|\n";
  const { text, at } = drawn(score);
  assert.equal(text, "K:C\nV: Vocal\nC4|\nP:verse\nD4|\n");
  assert.equal(at.length, text.length + 1);
  const crlf = "X:1\r\nK:C\r\nC4|\r\n";
  assert.equal(drawn(crlf).text, crlf);
  for (const bit of ["C4", "D4"]) assert.equal(at[text.indexOf(bit)], score.indexOf(bit), bit);
});

test("moved : la note change de degré, sans altération, octaves comprises", () => {
  const cases = [["^F4", 1, "G4"], ["^F4", -1, "E4"], ["B4", 1, "c4"], ["c4", -1, "B4"],
                 ["B,8", 1, "C8"], ["B,8", -7, "B,,8"], ["C8", -1, "B,8"], ["c4", 7, "c'4"]];
  for (const [note, steps, want] of cases) {
    const i = SCORE.indexOf(note);
    assert.equal(moved(SCORE, i, i + note.length, steps),
                 SCORE.slice(0, i) + want + SCORE.slice(i + note.length), `${note} ${steps}`);
  }
});

test("moved : une note tenue bouge d'un bloc, prise par l'un ou l'autre bout", () => {
  const want = SCORE.replace("b8-", "c'8-").replace('"Gm"b8', `"Gm"c'8`);
  for (const bit of ["b8-", '"Gm"b8']) {
    const i = SCORE.indexOf(bit);
    assert.equal(moved(SCORE, i, i + bit.length, 1), want, bit);
  }
});

test("moved : sans note à cet endroit, rien ne change", () => {
  for (const bit of ["z4", "K:Bb", "% verse", "V: Vocal", "Z2"]) {
    const i = SCORE.indexOf(bit);
    assert.equal(moved(SCORE, i, i + bit.length, 2), SCORE, bit);
  }
});

test("moved : ornements, commentaires et reprises ne sont pas des notes", () => {
  const score = "K:C\n!fermata!C4{g}D4+accent+E4|b8-% bridge\nb8|\nc:|\n";
  for (const [bit, from, to] of [["!fermata!C4", "C4", "D4"], ["{g}D4", "D4", "E4"], ["+accent+E4", "E4", "F4"], ["c:|", "c:|", "d:|"]]) {
    const i = score.indexOf(bit);
    assert.equal(moved(score, i, i + bit.length, 1), score.replace(from, to), bit);
  }
  const i = score.indexOf("b8-");
  assert.equal(moved(score, i, i + 3, -1), score.replace("b8-", "a8-").replace("\nb8", "\na8"));
});

test("tempo : lu et réécrit, absent sans erreur", () => {
  assert.equal(tempo(SCORE), 70);
  assert.equal(withTempo(SCORE, 96), SCORE.replace("=70", "=96"));
  assert.equal(tempo("X:1"), null);
  assert.equal(withTempo("X:1", 96), "X:1");
});
