// Un composant de la page monté SANS affichage — ce que son gabarit lit et
// appelle, rien du rendu — devant des réponses qui tardent : le test répond à
// chaque requête quand il veut.
import { afterEach } from "vitest";
import assert from "node:assert/strict";
import * as Vue from "vue";

const realFetch = globalThis.fetch;
/** Les requêtes sans réponse, la plus ancienne d'abord : {method, url, headers, body, signal, resolve}. */
export const pending = [];
const apps = [];
afterEach(() => {
  apps.splice(0).forEach((app) => app.unmount());
  globalThis.fetch = realFetch;
  pending.length = 0;
});

const { createApp } = Vue.createRenderer({ insert() {}, remove() {}, createComment: () => ({}),
                                           parentNode: () => null, nextSibling: () => null });

/** Ce que rend le setup() du composant, ses props (réactives), ses événements. */
export function mount(component, props = {}) {
  globalThis.fetch = (url, { method, headers, body, signal }) => new Promise((resolve) => pending.push({ method, url, headers, body, signal, resolve }));
  const given = Vue.reactive({ ...props });
  const events = [];
  let panel;
  const spied = { ...component, render: () => null,
                  setup: (p, ctx) => (panel = component.setup(p, ctx)) };
  const app = createApp({ render: () => Vue.h(spied, {
    ...given,
    onUnauthorized: () => events.push("unauthorized"),
    onOpen: (request) => {
      if (given.onOpen) given.onOpen(request);
      else events.push({ open: request });
    },
  }) });
  app.mount({});
  apps.push(app);
  return { panel, props: given, events };
}

export const settle = () => new Promise((r) => setImmediate(r));

/** Répond à la plus ancienne requête en attente de cette route ; rend son corps. */
export async function reply(method, url, body, status = 200) {
  const i = pending.findIndex((r) => r.method === method && r.url === url);
  assert.ok(i >= 0, `${method} ${url} attendu, en attente : ${pending.map((r) => `${r.method} ${r.url}`)}`);
  const [asked] = pending.splice(i, 1);
  asked.resolve({ ok: status < 400, status, json: async () => body });
  await settle();
  return asked.body === undefined ? undefined : JSON.parse(asked.body);
}
