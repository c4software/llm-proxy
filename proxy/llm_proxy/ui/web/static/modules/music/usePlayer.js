// @ts-check
/*
  L'ÉCOUTE d'un morceau de la bibliothèque : un seul lecteur (`player`, une
  balise <audio> de la vue), donc un seul morceau à la fois.
*/
import { reactive, ref } from "vue";

/** @param {any} t */
export const audioUrl = (t) => `/ui/music/tracks/${encodeURIComponent(t.id)}/audio`;

/** `failed` : le morceau écouté ne se lit pas. @param {{failed: () => void}} o */
export function usePlayer({ failed }) {
  // Le morceau écouté, sa position (s), et s'il joue.
  const playing = reactive({ id: "", at: 0, on: false });
  /** @type {import("vue").Ref<HTMLAudioElement | null>} */
  const player = ref(null);

  /** @param {any} t */
  const sounding = (t) => playing.id === t.id && playing.on;
  /** Écoute un morceau ; celui qu'on écoute : pause ou reprise. @param {any} t */
  function listen(t) {
    const el = player.value;
    if (sounding(t)) return el.pause();
    if (playing.id !== t.id) {
      Object.assign(playing, { id: t.id, at: 0 });
      el.src = audioUrl(t);
    }
    // Un refus (morceau illisible) arrive par l'événement `error` ; un
    // morceau quitté avant d'avoir commencé n'en est pas un.
    return el.play().catch(() => {});
  }
  /** @param {Event} e */
  function seek(e) {
    player.value.currentTime = playing.at = /** @type {HTMLInputElement} */ (e.target).valueAsNumber;
  }
  function silence() {
    player.value.pause();
    Object.assign(playing, { id: "", at: 0, on: false });
  }
  function unplayable() {
    if (!playing.id) return;
    silence();
    failed();
  }
  /** Un morceau supprimé ne joue plus. @param {string} id */
  const forget = (id) => { if (playing.id === id) silence(); };

  return { player, playing, sounding, listen, seek, unplayable, forget };
}
