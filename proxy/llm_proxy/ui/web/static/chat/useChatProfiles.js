// @ts-check
// Composable des PROFILS du chat : des réglages de conversation nommés
// (modèle, prompt système, réflexion, température, outils), gardés par le
// proxy avec le compte (/ui/profiles, storage/profiles.py).
import { ref, watch } from "vue";
import { call } from "../lib/http.js";
import { uuid } from "../lib/uuid.js";
import * as replies from "./replies.js";

const at = (/** @type {string} */ id) => "/ui/profiles/" + encodeURIComponent(id);
// Un nom comme le proxy le garde (storage/owned.py), et la même casse.
const plain = (/** @type {string} */ name) => name.trim().replace(/\s+/g, " ");
const same = (/** @type {string} */ a, /** @type {string} */ b) => plain(a).toLowerCase() === plain(b).toLowerCase();

/** @param {{current: any, client: () => string, models: any, available: any, families: any,
 *   deviceOn: any, setDevice: (keys: string[]) => void, onUnauthorized: () => void}} o
 * `available` : les outils du proxy offerts (un Set) ; `families` : ceux du
 * navigateur ; `deviceOn`, `setDevice` : ceux de la conversation. */
export function useChatProfiles({ current, client, models, available, families, deviceOn, setDevice, onUnauthorized }) {
  /** @type {import("vue").Ref<any[]>} */
  const profiles = ref([]);
  const byName = () => profiles.value.sort((a, b) => a.name.localeCompare(b.name));

  // Ceux du compte connecté ; un autre compte entre-temps : sa réponse seule compte.
  watch(client, async (who) => {
    profiles.value = [];
    try {
      const { data } = await call("GET", "/ui/profiles");
      if (client() === who) profiles.value = data;
    } catch (e) {
      if (client() === who && e.status === 401) onUnauthorized();
    }
  }, { immediate: true });

  /** `run` demande au proxy, `then` met à jour la liste — sauf si le compte
   * a changé entre-temps. @param {string} cid @param {string} done
   * @param {() => Promise<any>} run @param {(got: any) => void} then
   * @returns {Promise<boolean>} */
  async function change(cid, done, run, then) {
    const who = client();
    try {
      const got = await run();
      if (client() !== who) return false;
      then(got);
      replies.say(cid, done);
      return true;
    } catch (e) {
      if (client() !== who) return false;
      if (e.status === 401) onUnauthorized();
      else replies.say(cid, "Profil : " + e.message);
      return false;
    }
  }

  const named = (/** @type {string} */ name) => profiles.value.find((p) => same(p.name, name));

  /** Les réglages de la conversation affichée, sous ce nom : un profil de
   * plus, ou à la place de celui qui le porte. @param {string} name */
  function saveProfile(name) {
    const c = current.value, old = named(name);
    return change(c.id, `Profil « ${plain(name)} » enregistré.`, () => call("PUT", at(old ? old.id : uuid()), {
      name, model: c.model || "", system: c.system || "", reasoning: c.reasoning || "auto",
      temperature: c.temperature ?? null, tools: c.tools, device: deviceOn.value }), (got) => {
      profiles.value = [...profiles.value.filter((p) => p.id !== got.id), got];
      byName();
    });
  }

  /** @param {any} p */
  const removeProfile = (p) => change(current.value.id, `Profil « ${p.name} » supprimé.`,
    () => call("DELETE", at(p.id)),
    () => { profiles.value = profiles.value.filter((x) => x.id !== p.id); });

  /** Les réglages du profil dans la conversation affichée ; ce qui n'est
   * plus offert (modèle, outil) est laissé de côté. @param {string} id */
  function useProfile(id) {
    const c = current.value, p = profiles.value.find((x) => x.id === id);
    if (!c || !p) return;
    const { system, reasoning, temperature } = p;
    Object.assign(c, { system, reasoning, temperature, tools: p.tools.filter((t) => available.value.has(t)) });
    setDevice(p.device.filter((k) => families.value.some((f) => f.key === k)));
    const offered = models.value.some((m) => m.id === p.model);
    if (offered) c.model = p.model;
    replies.say(c.id, `Profil « ${p.name} » appliqué${offered ? "" : `, sans son modèle : ${p.model || "aucun"} n'est pas au catalogue`}.`);
  }

  return { profiles, named, saveProfile, removeProfile, useProfile };
}
