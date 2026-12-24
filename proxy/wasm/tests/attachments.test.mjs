// Les pièces jointes du chat (web/static/chat/attachments.js) : leurs
// bornes, leur genre, et leur départ vers le proxy (history.js).
import "./setup.mjs";
import { afterEach, test } from "vitest";
import assert from "node:assert/strict";
import { readAttachment, tooBig } from "../../llm_proxy/ui/web/static/chat/attachments.js";
import { save, withBytes } from "../../llm_proxy/ui/web/static/chat/history.js";

const fetched = globalThis.fetch;
afterEach(() => { globalThis.fetch = fetched; });

const file = (type, bytes, name = "f") => new File([new Uint8Array(bytes)], name, { type });

test("un audio est borné par la taille que rend le proxy, une image aussi sous 8 Mo", () => {
  for (const [kind, bytes, assetMax, refused] of [
    ["audio", 2001, 2000, "audio de plus de 2 Ko"],
    ["audio", 2000, 2000, ""],
    ["audio", 30_000_000, 40_000_000, ""],
    ["image", 2001, 2000, "image de plus de 2 Ko"],
    ["image", 8_000_001, 40_000_000, "image de plus de 8,0 Mo"],
    ["image", 8_000_000, 40_000_000, ""],
  ]) {
    assert.equal(tooBig(kind, bytes, assetMax), refused, `${kind} ${bytes} / ${assetMax}`);
  }
});

test("sans borne lisible, l'audio passe (le proxy jugera) et l'image garde ses 8 Mo", () => {
  for (const assetMax of [undefined, null, NaN, -1, "20000000"]) {
    assert.equal(tooBig("audio", 50_000_000, assetMax), "", String(assetMax));
    assert.equal(tooBig("image", 8_000_001, assetMax), "image de plus de 8,0 Mo", String(assetMax));
  }
});

test("readAttachment applique ces bornes avant de lire le fichier", async () => {
  await assert.rejects(readAttachment(file("audio/wav", 11), 10), /^Error: audio de plus de 1 Ko$/);
  await assert.rejects(readAttachment(file("image/png", 11, "a.png"), 10), /^Error: image de plus de 1 Ko$/);
  await assert.rejects(readAttachment(file("application/pdf", 11, "a.pdf"), 10), /^Error: fichier de plus de 1 Ko$/);
  await assert.rejects(readAttachment(file("text/csv", 300_000, "a.csv"), 1000), /^Error: fichier de plus de 1 Ko$/);
});

test("un tableur, un PDF ou un texte trop long pour le message se joint comme fichier, octets intacts", async () => {
  const xlsx = await readAttachment(file("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                         [0x50, 0x4b, 0, 255], "ventes.xlsx"), 1e6);
  assert.deepEqual([xlsx.kind, xlsx.name, xlsx.size], ["file", "ventes.xlsx", 4]);
  assert.match(xlsx.data, /^data:[^,]*;base64,UEsA\/w==$/);
  for (const [type, bytes, name, kind] of [
    ["", 10, "sans-extension", "file"],
    ["text/plain", [104, 0, 105], "binaire.txt", "file"],
    ["application/json", [123, 125], "a", "text"],
    ["text/csv", new Array(256 * 1024).fill(65), "court.csv", "text"],
    ["text/csv", new Array(256 * 1024 + 1).fill(65), "long.csv", "file"],
    // Images et audios : ceux que le proxy reconnaît ; le reste est un fichier.
    ["image/webp", 10, "a.webp", "image"],
    ["image/tiff", 10, "a.tiff", "file"],
    ["image/svg+xml", [60, 115, 118, 103, 62], "a.svg", "text"],
    ["audio/x-m4a", 10, "a.m4a", "audio"],
    ["", 10, "a.mp3", "audio"],
    ["audio/webm;codecs=opus", 10, "micro", "audio"],
    ["audio/3gpp", 10, "a.3gp", "audio"],
    ["audio/midi", 10, "a.mid", "file"],
  ]) assert.equal((await readAttachment(file(type, bytes, name), 1e6)).kind, kind, name);
});

test("un fichier vide est refusé : le proxy n'en garderait rien", async () => {
  for (const name of ["VERROU", "a.xlsx", "a.png", "a.txt"]) {
    await assert.rejects(readAttachment(file("", 0, name), 1e6), /^Error: fichier vide$/, name);
  }
});

test("l'enregistrement met à part chaque pièce jointe, celles en file comprises, sans qu'une image illisible le bloque", async () => {
  const sent = [];
  globalThis.fetch = async (url, o) => {
    const body = JSON.parse(o.body);
    sent.push([o.method, url, body]);
    return new Response(JSON.stringify(url === "/ui/assets" ? { url: `/ui/assets/${body.name}` } : { rev: 1 }),
                        { headers: { "content-type": "application/json" } });
  };
  const at = (kind, name) => ({ kind, name, data: `data:x/y;base64,${btoa(name)}` });
  const conv = { id: "c1", messages: [{ role: "user", attachments: [at("file", "a.xlsx"), at("image", "cassee.png")] }],
                 queue: [{ id: "q", text: "ensuite", attachments: [at("file", "b.pdf"), { kind: "text", name: "n.txt", data: "é" }] }] };
  await save(conv);
  const assets = sent.filter(([, url]) => url === "/ui/assets").map(([, , b]) => [b.name, b.produced]);
  assert.deepEqual(assets, [["a.xlsx", true], ["cassee.png", true], ["b.pdf", true]]);
  const [method, , doc] = sent.at(-1);
  assert.equal(method, "PUT");
  assert.equal(doc.queue[0].attachments[0].data, "/ui/assets/b.pdf");
  assert.ok(!JSON.stringify(doc).includes("base64"), "aucun octet dans le document");
  // Repris de la file, ses pièces jointes repartiront avec leurs octets : le
  // proxy efface ce que la conversation ne cite plus.
  const back = await withBytes(conv.queue[0].attachments);
  assert.deepEqual(back.map((a) => a.data), [`data:x/y;base64,${btoa("b.pdf")}`, "é"]);
  assert.equal(conv.queue[0].attachments[0].data, "/ui/assets/b.pdf", "la file, elle, ne change pas");
});
