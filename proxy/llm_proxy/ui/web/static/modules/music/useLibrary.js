// @ts-check
/*
  La BIBLIOTHÈQUE du compte et sa GÉNÉRATION en cours (/ui/music) : lues
  ensemble à l'ouverture et au retour sur l'onglet, puis la génération
  seule toutes les POLL_MS, tant qu'elle n'est pas finie et que la vue est
  affichée. launch(demande) la lance, cancel() l'arrête.
*/
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { call } from "../../lib/http.js";

const POLL_MS = 2000;

/** `active` : la vue est-elle affichée ? `fail`, `ok` : ce que devient
 * l'erreur affichée. @param {{active: () => boolean, fail: (e: any) => void, ok: () => void}} o */
export function useLibrary({ active, fail, ok }) {
  const limits = ref(null);
  const job = ref(null);
  const tracks = ref([]);
  const used = ref(0);
  const tick = ref(Date.now());
  let timer = null;
  let polling = false;
  // L'instant (horloge de la page) où l'état de la génération a été lu.
  let readAt = Date.now();

  const running = computed(() => !!job.value && ["queued", "running"].includes(job.value.state));

  async function load() {
    try {
      const r = await call("GET", "/ui/music");
      limits.value = r.limits;
      job.value = r.job;
      readAt = Date.now();
      tracks.value = r.tracks;
      used.value = r.used;
      ok();
    } catch (e) { fail(e); }
  }

  // Une lecture à la fois : une réponse lente ne se croise pas avec la suivante.
  async function poll() {
    tick.value = Date.now();
    if (polling || !active() || document.hidden || !running.value) return;
    polling = true;
    try {
      const r = await call("GET", "/ui/music/jobs/current");
      // Finie (celle-ci ou une autre du compte, lancée d'un autre onglet),
      // ou oubliée par le proxy (redémarré) : la bibliothèque a pu changer.
      // load() rend l'état et la bibliothèque ensemble : la carte fantôme
      // laisse place au morceau d'un coup, sans trou entre les deux. Une
      // seule fois : sans génération en cours, poll ne lit plus rien.
      if (r.job && ["queued", "running"].includes(r.job.state)) {
        job.value = r.job;
        readAt = Date.now();
      } else await load();
    } catch (e) { fail(e); } finally { polling = false; }
  }

  // L'état sans les secondes : ce qu'annonce un lecteur d'écran.
  const jobState = computed(() => !job.value ? ""
    : job.value.state === "queued" ? "en file d'attente"
    : job.value.state !== "running" ? ""
    : job.value.step === "plan" ? "écriture de la partition"
    : job.value.step === "render" ? "rendu du son" : "composition");
  const jobText = computed(() => {
    const j = job.value;
    if (!j) return "";
    // Le temps écoulé selon l'horloge du proxy (`now`, à la lecture),
    // plus ce qui s'est passé dans la page depuis cette lecture : aucun
    // écart d'horloge entre les deux n'entre dans le calcul.
    const since = (t) => Math.max(0, Math.round((j.now - t + (tick.value - readAt)) / 1000));
    if (j.state === "queued") return "en file d'attente…";
    if (j.state === "running") return [
      jobState.value, j.progress != null && `${j.progress} %`, `${since(j.started)} s`].filter(Boolean).join(" · ");
    // Terminée, le morceau entre dans la bibliothèque ; annulée, la page
    // vient de le demander : rien à dire de plus. Seul un échec se dit.
    if (j.state === "failed") return "échec : " + (j.error || "raison inconnue");
    return "";
  });

  /** Lance une génération ; lève l'erreur du proxy s'il la refuse. @param {any} body */
  async function launch(body) {
    job.value = await call("POST", "/ui/music/jobs", body);
    readAt = Date.now();
    ok();
  }

  async function cancel() {
    try { await call("DELETE", "/ui/music/jobs/current"); await load(); } catch (e) { fail(e); }
  }

  watch(active, (on) => { if (on) load(); });
  onMounted(() => { load(); timer = setInterval(poll, POLL_MS); });
  // Quitter la page (fermer l'onglet, recharger, aller ailleurs) pendant
  // une génération du compte : le navigateur demande confirmation, avec
  // son propre texte. Changer de vue dans l'application, non : la
  // génération continue côté proxy.
  /** @param {BeforeUnloadEvent} e */
  function stay(e) {
    e.preventDefault();
    e.returnValue = "";
  }
  watch(running, (on) => {
    if (on) window.addEventListener("beforeunload", stay);
    else window.removeEventListener("beforeunload", stay);
  }, { immediate: true });
  onUnmounted(() => {
    clearInterval(timer);
    window.removeEventListener("beforeunload", stay);
  });

  return { limits, tracks, used, load, job, running, jobText, jobState, launch, cancel };
}
