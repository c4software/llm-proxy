// @ts-check
/*
  Ce que la page met dans une requête du chat — sans Vue, testé hors du
  navigateur (proxy/wasm/tests/api.test.mjs).

    history(conv, upto, guidance)  l'échange, que le PROXY met en messages
                                   (ui/chat_history.py : x_history,
                                   /ui/chat/messages, /ui/chat/compact)
    takesFiles(specs)              un de ces outils prend-il des fichiers ?
    requestTools(conv, ctx, o)     les outils d'une requête : hébergés, de
                                   la page, leurs consignes, leur état

  EN AJOUT SEUL (tools/contract.js) : une requête commence exactement
  comme la précédente — même prompt système, messages passés tels qu'ils
  ont été envoyés. L'état des outils, qui change, est gardé sur le message
  de l'utilisateur de son tour (`m.state`, fixé à l'envoi) et joint par le
  proxy quand il diffère du précédent : rejoué à l'identique ensuite.
*/
import * as tools from "./tools/index.js";

/** Les champs d'un message que le proxy lit pour bâtir l'échange. */
const SENT = ["role", "content", "state", "attachments", "wakeup", "reminder", "task",
              "steps", "final", "running", "error"];

/** Une pièce jointe telle qu'elle part : un fichier (`file`) sans ses
 * octets, que le proxy ne lit pas. @param {any} a */
const sent = (a) => (a.kind === "file" ? { kind: a.kind, name: a.name, size: a.size } : a);

/** L'échange jusqu'au message `upto` (exclu) et les tours d'outils déjà
 * faits de la réponse `upto`, pour le proxy (chat_history.from_page) :
 * la conversation, même jamais gardée (incognito), réduite à ce qu'il
 * lit ; `guidance` : les consignes des outils cochés.
 * @param {any} conv @param {number} upto @param {string} [guidance] */
export function history(conv, upto, guidance = "") {
  const messages = conv.messages.slice(0, upto + 1).map((/** @type {any} */ m) =>
    Object.fromEntries(SENT.filter((k) => m[k] !== undefined)
      .map((k) => [k, k === "attachments" && m[k] ? m[k].map(sent) : m[k]])));
  return { conversation: { system: conv.system || "", temperature: conv.temperature,
                           reasoning: conv.reasoning, messages },
           upto, guidance };
}

/** Un de ces outils (leurs déclarations) prend-il des fichiers par leur nom
 * (dossier ouvert, pièces jointes) ? @param {any[]} specs */
export const takesFiles = (specs) => specs.some((t) => {
  const { files } = t.function.parameters.properties || {};
  return !!files && !!files.items && files.items.type === "string";
});

/** Les outils d'une requête. Incognito : rien de persistant, donc pas
 * l'outil `memory` ; ce que le modèle ne sait pas faire (`caps`) n'est pas
 * envoyé. Ceux de la page (tools/) : ceux des familles actives — le
 * dossier s'il est ouvert. `guidance` : les consignes des uns et des
 * autres, au prompt système. Pose `ctx.hosted` : les fonctions des outils
 * hébergés présentés (`groups`, ceux de /ui/session), ce qu'un programme du
 * Code Mode peut appeler.
 * @param {any} conv @param {any} ctx
 * @param {{caps: any, available: Set<string>, families: string[],
 *   groups?: {type: string, tools: string[], guidance?: string}[]}} o */
export function requestTools(conv, ctx, { caps, available, families, groups = [] }) {
  const hosted = caps.hostedTools ? conv.tools.filter((/** @type {string} */ t) => available.has(t)
    && !(conv.incognito && t === "memory")) : [];
  const shown = groups.filter((g) => hosted.includes(g.type));
  ctx.hosted = shown.flatMap((g) => g.tools);
  if (!caps.folder) ctx.ws = null;
  const page = tools.specs(ctx, families)
    .filter((/** @type {any} */ t) => !caps.pageTools || caps.pageTools.includes(t.function.name));
  return { hosted, page,
           guidance: [...shown.map((g) => g.guidance), tools.guidance(ctx, families)].filter(Boolean).join("\n\n"),
           state: tools.state(ctx, families) };
}
