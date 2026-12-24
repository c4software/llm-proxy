<script>
// @ts-check
/*
  La puce d'un appel d'outil dans le fil (ChatThread, et la page d'une
  conversation partagée) : son nom, un résumé, son état. Dépliée, à tout
  moment : ses arguments — pendant que le modèle les écrit, la vue suit la
  fin du texte —, puis le début du résultat. Le détail n'est calculé que
  déplié : un artifact qui s'écrit change plusieurs fois par seconde.
*/
import { computed, nextTick, ref, watch } from "vue";
import { num } from "../lib/format.js";
import { callArguments } from "../lib/partialjson.js";

export default {
  props: {
    c: { type: Object, required: true },
    summary: { type: String, default: "" },
  },
  setup(props) {
    const open = ref(false);
    const detail = ref(null);
    const writing = computed(() => props.c.status === "writing");
    const args = computed(() => Object.entries(callArguments(props.c.arguments)).map(([name, v]) => ({
      name, text: typeof v === "string" ? v : JSON.stringify(v, null, 2) })));
    // Suivre la fin jusqu'au résultat, sauf si l'utilisateur est remonté lire.
    const live = (/** @type {string} */ status) => status === "writing" || status === "running";
    watch(() => [open.value, props.c.arguments, props.c.status], async ([, , now], [, , before]) => {
      const el = detail.value;
      if (!live(now) && !live(before) || (el && el.scrollHeight - el.scrollTop - el.clientHeight > 40)) return;
      await nextTick();
      if (detail.value) detail.value.scrollTop = detail.value.scrollHeight;
    });
    return { open, detail, writing, args, num };
  },
};
</script>

<template>
  <details class="tool" :class="c.status" @toggle="open = /** @type {HTMLDetailsElement} */ ($event.target).open">
    <summary>
      <i class="state"></i><b>{{ c.name }}</b>
      <span class="arg">{{ summary }}</span>
      <span class="dim" v-if="writing">écriture… {{ num(c.chars) }} car.</span>
      <span class="dim" v-else-if="c.status === 'running'">en cours…</span>
      <span class="dim" v-else-if="c.status === 'limit'">limite d'appels atteinte</span>
      <span class="dim" v-else-if="c.chars !== undefined">{{ num(c.chars) }} car.</span>
    </summary>
    <div class="tool-detail" ref="detail" v-if="open">
      <template v-for="a in args" :key="a.name">
        <p class="dim">{{ a.name }}</p>
        <pre>{{ a.text }}</pre>
      </template>
      <p class="dim" v-if="!args.length && !writing">sans argument</p>
      <template v-if="c.preview">
        <p class="dim">résultat</p>
        <pre>{{ c.preview }}{{ c.chars > c.preview.length ? "\n…" : "" }}</pre>
      </template>
      <p class="dim" v-else-if="c.status === 'running'">Le résultat s'affiche ici à la fin de l'appel.</p>
    </div>
  </details>
</template>
