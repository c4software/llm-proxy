// @ts-check
/*
  Lire un JSON qui s'écrit encore (les arguments d'un appel d'outil en
  flux, la réponse JSON de Gemini Nano) : la valeur d'une chaîne
  (partialString), l'objet entier (partialObject), même inachevés ; et les
  arguments d'un appel (callArguments).
*/
// La valeur de la chaîne `key` de `raw`, même inachevée ; « » si elle
// n'a pas commencé.
export function partialString(raw, key) {
  const at = raw.search(new RegExp(`"${key}"\\s*:\\s*"`));
  if (at < 0) return "";
  let k = raw.indexOf('"', raw.indexOf(":", at)) + 1;
  let out = "";
  for (; k < raw.length; k++) {
    const ch = raw[k];
    if (ch === '"') break;
    if (ch !== "\\") { out += ch; continue; }
    const nx = raw[k + 1];
    if (nx === undefined) break;
    if (nx === "u") {
      if (k + 5 >= raw.length) break;
      out += String.fromCharCode(parseInt(raw.slice(k + 2, k + 6), 16));
      k += 5;
    } else {
      out += { n: "\n", t: "\t", r: "", b: "", f: "" }[nx] ?? nx;
      k += 1;
    }
  }
  return out;
}

/** L'objet JSON de `raw`, même inachevé : la chaîne ou le nombre en cours
 * s'arrête où il en est, une clé sans valeur manque encore ; {} si `raw`
 * n'est pas un objet. @param {string} raw @returns {Record<string, any>} */
export function partialObject(raw) {
  const text = String(raw || "");
  for (const candidate of [() => text, ...closings(text)]) {
    try {
      const got = JSON.parse(candidate());
      return got && typeof got === "object" && !Array.isArray(got) ? got : {};
    } catch { /* le suivant */ }
  }
  return {};
}

// Deux façons de finir un JSON coupé : refermer ce qui est ouvert, ou s'en
// tenir à la dernière valeur entière. Calculées si le texte n'est pas entier.
/** @param {string} text @returns {(() => string)[]} */
function closings(text) {
  let whole = "";
  return [() => {
    let open = "";                     // ce qu'il reste à fermer, le plus récent d'abord
    let string = false;
    let end = text.length;             // sans l'échappement coupé de la fin
    for (let k = 0; k < text.length; k++) {
      const ch = text[k];
      if (string) {
        if (ch === '"') string = false;
        else if (ch === "\\") {
          const size = text[k + 1] === "u" ? 6 : 2;
          if (k + size > text.length) { end = k; break; }
          k += size - 1;
        }
      } else if (ch === '"') string = true;
      else if (ch === "{" || ch === "[") {
        open = (ch === "{" ? "}" : "]") + open;
        whole = text.slice(0, k + 1) + open;
      } else if (ch === "}" || ch === "]") {
        open = open.slice(1);
        whole = text.slice(0, k + 1) + open;
      } else if (ch === ",") whole = text.slice(0, k) + open;
    }
    return text.slice(0, end) + (string ? '"' : "") + open;
  }, () => whole];
}

/** Les arguments d'un appel d'outil, lisibles à tout moment ; un texte qui
 * n'est pas un objet JSON devient {arguments: texte}.
 * @param {string} raw @returns {Record<string, any>} */
export function callArguments(raw) {
  const got = partialObject(raw);
  return Object.keys(got).length || /^\s*(\{\s*\}?\s*)?$/.test(raw || "") ? got : { arguments: raw };
}
