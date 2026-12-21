<script>
// @ts-check
/*
  L'onglet EN DIRECT de la page Activité, l'accueil de /ui : ce qui tourne
  maintenant sur le proxy et ce qui a tourné dans la fenêtre glissante
  (/ui/activity, ui/activity_routes.py), et les limites du client de la
  page (/ui/usage/agent, ui/agent_usage.py). Jamais de contenu. Seules
  les requêtes relayées y paraissent (pas les appels directs d'un outil ou
  de la musique à leur backend : ils sont dans les Statistiques).

  Un admin voit chaque compte nommé ; un autre compte, ses seules requêtes,
  et du proxy entier des nombres (`totals`). L'historique est dans
  l'onglet Statistiques.

  Relu toutes les REFRESH_MS (les limites toutes les LIMITS_MS), seulement
  quand l'onglet est affiché (`active`) et la page visible.
*/
import * as Vue from "vue";
import { call } from "../lib/http.js";
import { num, dur, timeLeft, TZ, sourceLabel } from "../lib/format.js";

const { ref, computed, watch, onMounted, onUnmounted } = Vue;

const REFRESH_MS = 5_000;
const LIMITS_MS = 30_000;

// La fenêtre d'une jauge de bucket (agent_usage : title).
const PERIODS = { Minute: " · sur la minute", Daily: " · sur la journée" };

/** Une part (0 à 1) en pourcentage ; deux décimales sous 1 %. */
function percent(p) {
  if (p > 0 && p < 0.0001) return "< 0,01 %";
  return p.toLocaleString("fr-FR", { style: "percent", maximumFractionDigits: p < 0.01 ? 2 : 0 });
}

const LiveView = {
  props: {
    active: { type: Boolean, default: false },   // l'onglet affiché
  },
  emits: ["unauthorized"],
  setup(props, { emit }) {
    const live = ref(null);
    const limits = ref([]);
    const error = ref("");
    const now = ref(Date.now() / 1000);
    let timers = [];
    let busy = false, busyLimits = false;

    async function load() {
      if (!props.active || document.hidden || busy) return;
      busy = true;
      try {
        live.value = await call("GET", "/ui/activity");
        now.value = Date.now() / 1000;
        error.value = "";
      } catch (e) {
        if (e.status === 401) emit("unauthorized");
        else error.value = e.message;
      } finally { busy = false; }
    }
    async function loadLimits() {
      if (!props.active || document.hidden || busyLimits) return;
      busyLimits = true;
      try {
        const rec = await call("GET", "/ui/usage/agent?tz=" + encodeURIComponent(TZ));
        limits.value = rec.limits || [];
      } catch (e) {
        if (e.status === 401) emit("unauthorized");
      } finally { busyLimits = false; }
    }
    const both = () => { load(); loadLimits(); };
    watch(() => props.active, (on) => { if (on) both(); });
    const onVisible = () => { if (!document.hidden) both(); };
    onMounted(() => {
      both();
      timers = [setInterval(load, REFRESH_MS), setInterval(loadLimits, LIMITS_MS)];
      document.addEventListener("visibilitychange", onVisible);
    });
    onUnmounted(() => {
      timers.forEach(clearInterval);
      document.removeEventListener("visibilitychange", onVisible);
    });

    const admin = computed(() => !!(live.value && live.value.admin));
    const minutes = computed(() => live.value ? Math.round(live.value.window_seconds / 60) : 0);
    const resets = (iso) => {
      const d = iso ? new Date(iso) : null;
      return d && !isNaN(d.getTime()) ? ` · réinitialisation le ${d.toLocaleDateString("fr-FR")}` : "";
    };
    const left = (deadline) => timeLeft(deadline - now.value);
    return { live, limits, error, admin, minutes, resets, left, percent, num, dur, sourceLabel, PERIODS };
  },
};

export default LiveView;
</script>

<template>
    <div class="config-keys usage">
      <p class="err" v-if="error" role="status">{{ error }}</p>
      <section class="panel" v-if="limits.length">
        <div class="panel-head"><h2>Limites</h2></div>
        <div class="quota-rows"><div class="quota-row">
          <div class="quota-line" v-for="(l, i) in limits" :key="i">
            <span class="quota-label">{{ l.label }}</span>
            <span class="quota-bar" role="meter" :aria-label="l.label"
                  :aria-valuenow="Math.round(l.percent * 100)" aria-valuemin="0" aria-valuemax="100">
              <i :style="{ width: (l.percent * 100) + '%' }" :class="{ high: l.percent >= 0.8 }"></i></span>
            <span class="quota-text long">{{ percent(l.percent) }}{{ PERIODS[l.title] || "" }}{{ resets(l.resetsAt) }}</span>
          </div>
        </div></div>
      </section>

      <section class="panel" v-if="live">
        <div class="panel-head"><h2>Sur le proxy</h2>
          <span class="dim">{{ minutes }} dernières minutes<template v-if="!admin"> · tous comptes confondus</template></span></div>
        <div class="cards">
          <div class="card"><div class="label">En cours</div><div class="value">{{ num(live.totals.running) }}</div></div>
          <div class="card"><div class="label">Requêtes</div><div class="value">{{ num(live.totals.requests) }}</div></div>
          <div class="card"><div class="label">Tokens</div><div class="value">{{ num(live.totals.tokens) }}</div></div>
          <div class="card"><div class="label">Erreurs</div><div class="value">{{ num(live.totals.errors) }}</div></div>
          <div class="card"><div class="label">Comptes actifs</div><div class="value">{{ num(live.totals.accounts) }}</div></div>
        </div>
      </section>

      <section class="panel" v-if="live">
        <div class="panel-head"><h2>En cours</h2>
          <span class="dim">{{ admin ? "tous les comptes" : "les vôtres" }}</span></div>
        <div class="scroll" v-if="live.running.length"><table>
          <thead><tr><th v-if="admin">Compte</th><th>Source</th><th>Modèle</th><th>Backend</th><th>Depuis</th></tr></thead>
          <tbody><tr v-for="(r, i) in live.running" :key="i">
            <td v-if="admin">{{ r.account }}</td><td>{{ sourceLabel(r.source) }}</td>
            <td><code>{{ r.model }}</code></td><td>{{ r.backend }}</td><td>{{ dur(r.seconds) }}</td></tr></tbody>
        </table></div>
        <p class="note" v-else>Aucune requête en cours.</p>
      </section>

      <section class="panel" v-if="live && live.tasks.length">
        <div class="panel-head"><h2>Tâches longues en cours</h2></div>
        <div class="scroll"><table>
          <thead><tr><th v-if="admin">Compte</th><th>Modèle</th><th>Tours</th><th>Reste</th></tr></thead>
          <tbody><tr v-for="(t, i) in live.tasks" :key="i">
            <td v-if="admin">{{ t.account }}</td><td><code>{{ t.model }}</code></td>
            <td>{{ num(t.rounds) }}</td><td>{{ left(t.deadline) }}</td></tr></tbody>
        </table></div>
      </section>

      <section class="panel" v-if="live">
        <div class="panel-head"><h2>{{ minutes }} dernières minutes</h2>
          <span class="dim">{{ admin ? "par compte, source, modèle et backend" : "les vôtres, par source, modèle et backend" }}</span></div>
        <div class="scroll" v-if="live.recent.length"><table>
          <thead><tr><th v-if="admin">Compte</th><th>Source</th><th>Modèle</th><th>Backend</th>
            <th>Requêtes</th><th>Tokens</th><th>Erreurs</th></tr></thead>
          <tbody><tr v-for="(r, i) in live.recent" :key="i">
            <td v-if="admin">{{ r.account }}</td><td>{{ sourceLabel(r.source) }}</td>
            <td><code>{{ r.model }}</code></td><td>{{ r.backend }}</td>
            <td>{{ num(r.requests) }}</td><td>{{ num(r.tokens) }}</td>
            <td><span v-if="r.errors" class="err">{{ num(r.errors) }}</span><span v-else class="dim">0</span></td></tr></tbody>
        </table></div>
        <p class="note" v-else>Rien dans cette fenêtre.</p>
      </section>
    </div>
</template>
