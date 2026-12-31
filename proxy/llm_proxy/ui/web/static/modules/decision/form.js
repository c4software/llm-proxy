// @ts-check
/*
  Le formulaire de l'onglet DÉCISION en requête /v1/systemone, et sa réponse
  en barres à afficher. Une question : {type, text, options}, `options` une
  par ligne. « Choix » : « nom : description » (la description est
  facultative) ; « Échelle » : un niveau par ligne, du plus bas au plus haut.
*/

/** @typedef {{type: string, text: string, options: string}} Question */

export const TYPES = [{ id: "noul", label: "Oui / non" }, { id: "choice", label: "Choix" },
                      { id: "score", label: "Échelle" }];

/** @returns {Question} */
export const newQuestion = () => ({ type: "noul", text: "", options: "" });

/** @param {string} options */
const lines = (options) => options.split("\n").map((l) => l.trim()).filter(Boolean);

/** Les options d'un choix : [nom, description]. @param {string} options @returns {[string, string][]} */
const choices = (options) => lines(options).map((line) => {
  const m = /^(.+?)\s*:\s+(.+)$/.exec(line);
  return m ? [m[1], m[2]] : [line, line];
});

/** Un état écrit en JSON (objet ou liste) part en JSON, le reste en texte. @param {string} text */
function stateOf(text) {
  if (/^\s*[{[]/.test(text)) {
    try { return JSON.parse(text); } catch { /* du texte qui commence par une accolade */ }
  }
  return text.trim();
}

/** Le corps de la requête ; lève une Error dont le message se montre.
 * @param {string} model @param {string} state @param {Question[]} questions @param {string[]} images data URL */
export function toRequest(model, state, questions, images) {
  if (!state.trim() && !images.length) throw new Error("Donnez un état : du texte, du JSON ou une image.");
  if (!questions.length) throw new Error("Ajoutez une question.");
  const asked = questions.map(({ type, text, options }, i) => {
    const instructions = text.trim();
    if (!instructions) throw new Error(`Question ${i + 1} : écrivez la question.`);
    if (type === "noul") return [`q${i + 1}`, { type, instructions }];
    const names = type === "choice" ? choices(options).map(([name]) => name) : lines(options);
    if (names.length < 2) throw new Error(`Question ${i + 1} : donnez au moins deux ${type === "choice" ? "options" : "niveaux"}, un par ligne.`);
    if (new Set(names).size < names.length) throw new Error(`Question ${i + 1} : deux lignes portent le même nom.`);
    return [`q${i + 1}`, { type, instructions,
                           criteria: type === "choice" ? Object.fromEntries(choices(options)) : names }];
  });
  return { model, state: stateOf(state), questions: Object.fromEntries(asked),
           ...(images.length ? { images } : {}) };
}

/** Les réponses, dans l'ordre des questions posées : la réponse retenue et
 * la probabilité de chaque option. `mean` : la valeur moyenne d'une échelle,
 * de 0 (premier niveau) à `max`.
 * @param {Question[]} questions @param {Record<string, any>} answers */
export function toResults(questions, answers) {
  return questions.map(({ type, text, options }, i) => {
    const got = (answers || {})[`q${i + 1}`];
    const value = type === "noul" ? got?.noul : type === "score" ? got?.score : 0;
    if (!got || typeof value !== "number") return { text, answer: "", bars: [] };
    const p = got.probabilities || {};
    const bars = type === "noul" ? [{ label: "Oui", p: got.noul }, { label: "Non", p: 1 - got.noul }]
      : type === "choice" ? choices(options).map(([name]) => ({ label: name, p: p[name] ?? 0 }))
        : lines(options).map((level, n) => ({ label: level, p: p[n] ?? 0 }));
    const best = bars.reduce((a, b) => (b.p > a.p ? b : a));
    return { text, answer: best.label, bars,
             ...(type === "score" ? { mean: got.score, max: bars.length - 1 } : {}) };
  });
}
