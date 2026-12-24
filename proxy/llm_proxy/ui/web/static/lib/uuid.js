// @ts-check
/*
  Un identifiant tiré au hasard (UUID v4). crypto.randomUUID n'existe que
  dans un contexte sécurisé (HTTPS, ou localhost) ; getRandomValues, partout :
  la page marche aussi servie en HTTP sur un réseau local.
*/
export function uuid() {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 0x0f) | 0x40;      // version 4
  bytes[8] = (bytes[8] & 0x3f) | 0x80;      // variante RFC 9562
  const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
  return hex.replace(/^(.{8})(.{4})(.{4})(.{4})/, "$1-$2-$3-$4-");
}
