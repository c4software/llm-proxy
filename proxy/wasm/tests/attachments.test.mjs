// Les pièces jointes du chat (web/static/chat/attachments.js) : leurs bornes.
import { test } from "vitest";
import assert from "node:assert/strict";
import { readAttachment, tooBig } from "../../llm_proxy/ui/web/static/chat/attachments.js";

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
});
