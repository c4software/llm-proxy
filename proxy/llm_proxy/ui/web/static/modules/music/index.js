// @ts-check
/*
  Le module MUSIQUE : l'onglet d'un compte dont le proxy a un modèle de
  musique servi, ou qui a déjà des morceaux (/ui/session, `music`).
*/
import { lazy } from "../../lib/lazy.js";

export default {
  id: "music",
  label: "Musique",
  tab: {
    icon: "M9 18V5l11-2v13M3 18a3 3 0 1 0 6 0a3 3 0 1 0-6 0M14 16a3 3 0 1 0 6 0a3 3 0 1 0-6 0",
    component: lazy(() => import("./MusicView.vue")),
    missing: "La génération de musique n'est pas disponible sur ce proxy pour l'instant.",
    props: (/** @type {any} */ { music, chat }) => music && { served: music.served, chat: !!(chat && chat.enabled) },
  },
};
