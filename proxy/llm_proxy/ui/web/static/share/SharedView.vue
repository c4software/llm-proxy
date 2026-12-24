<script>
// @ts-check
/*
  Une conversation partagée, en lecture seule : la copie que rend
  /share/<jeton>/data (storage/shares.py dit ce qu'elle contient). Le fil a
  l'habillage du chat (styles/chat.css), sans ses actions ; le raisonnement
  et les outils n'y sont que si le partage les montre.
*/
import { onMounted, ref } from "vue";
import ToolCall from "../chat/ToolCall.vue";
import { SLOT_MARK, argText, timeline } from "../chat/turn.js";
import { Markdown, onMarkdownClick } from "../lib/markdown.js";
import { useCopyText } from "../lib/files.js";
import { fullDay } from "../lib/format.js";
import { callArguments } from "../lib/partialjson.js";

// Ce qui a écrit un message à la place de l'auteur.
const ORIGINS = { webhook: "reçu par un webhook", reminder: "rappel, mené par le proxy",
                  task: "tâche longue, menée par le proxy", wakeup: "réveil programmé par le modèle" };

export default {
  components: { ToolCall },
  setup() {
    const conv = ref(/** @type {any} */ (null));
    const error = ref("");
    const copy = useCopyText(() => {});
    const here = location.pathname;
    onMounted(async () => {
      try {
        const r = await fetch(here + "/data");
        if (r.status === 404) throw new Error("Ce lien n'existe pas, ou plus.");
        if (!r.ok) throw new Error(`La conversation n'a pas pu être lue (HTTP ${r.status}).`);
        const got = await r.json();
        document.title = got.title || document.title;
        conv.value = got;
      } catch (e) { error.value = e.message; }
    });
    // Un graphique interactif du chat est une carte de la page, pas du texte.
    const html = (/** @type {string} */ text) => Markdown.render(text.replace(SLOT_MARK, "*(graphique interactif : non partagé)*"));
    return {
      conv, error, timeline, html,
      src: (/** @type {any} */ a) => `${here}/assets/${a.asset}`,
      summary: (/** @type {any} */ c) => argText(callArguments(c.arguments)),
      onClick: (/** @type {MouseEvent} */ e) => onMarkdownClick(e, copy),
      day: fullDay, ORIGINS,
    };
  },
};
</script>

<template>
  <main class="shared" @click="onClick">
    <div class="boot" role="status" v-if="!conv">
      <template v-if="error">{{ error }}</template>
      <template v-else><span class="spinner" aria-hidden="true"></span> Chargement…</template>
    </div>
    <template v-else>
      <header>
        <h1>{{ conv.title }}</h1>
        <p class="sub">Conversation partagée le {{ day(conv.created) }}, en lecture seule</p>
      </header>
      <div class="shared-thread">
        <article v-for="m in conv.messages" :key="m.id" class="msg" :class="m.role">
          <div class="msg-origin" v-if="m.origin">{{ ORIGINS[m.origin] }}</div>
          <div class="bubble" v-if="m.role === 'user'">
            <div class="attachments" v-if="m.attachments">
              <template v-for="(a, i) in m.attachments" :key="i">
                <img v-if="a.asset && a.kind === 'image'" :src="src(a)" :alt="a.name">
                <audio v-else-if="a.asset" class="gen-audio" controls preload="metadata" :src="src(a)"></audio>
                <span v-else class="chip file">{{ a.name }}</span>
              </template>
            </div>
            <div class="text" v-if="m.content">{{ m.content }}</div>
          </div>
          <template v-else>
            <template v-for="t in [timeline(m)]" :key="'t' + m.id">
              <details class="reasoning" v-if="t.head">
                <summary><span class="r-label">Raisonnement</span></summary>
                <div class="md" v-html="html(t.head)"></div>
              </details>
              <template v-for="(seg, k) in t.segments" :key="k">
                <details class="reasoning" v-if="seg.reasoning">
                  <summary><span class="r-label">Raisonnement</span></summary>
                  <div class="md" v-html="html(seg.reasoning)"></div>
                </details>
                <div class="gen-images" v-if="k === t.segments.length - 1 && m.attachments"
                     :class="{ multi: m.attachments.length > 1 }">
                  <template v-for="(a, i) in m.attachments" :key="i">
                    <a v-if="a.asset && a.kind === 'image'" class="gen-image" :href="src(a)" target="_blank" rel="noopener"
                       title="Ouvrir l'image"><img :src="src(a)" :alt="a.name"></a>
                    <audio v-else-if="a.asset" class="gen-audio" controls preload="metadata" :src="src(a)"></audio>
                    <span v-else class="chip file">{{ a.name }}</span>
                  </template>
                </div>
                <div class="md" v-if="seg.content.trim()" v-html="html(seg.content)"></div>
                <div class="tool-calls" v-if="seg.tools.length">
                  <tool-call v-for="c in seg.tools" :key="c.id" :c="c" :summary="summary(c)"></tool-call>
                </div>
              </template>
            </template>
            <div class="out-files" v-if="m.files.length">
              <span class="chip file" v-for="f in m.files" :key="f.name" title="Le contenu n'est pas partagé">{{ f.name }}</span>
            </div>
            <div class="sources" v-if="m.sources.length">
              <a v-for="s in m.sources" :key="s.url" :href="s.url" target="_blank" rel="noopener noreferrer"
                 :title="s.url">{{ s.title || s.url }}</a>
            </div>
            <p class="msg-warn" v-if="m.partial">Réponse incomplète.</p>
            <div class="msg-meta" v-if="m.model"><span>{{ m.model }}</span></div>
          </template>
        </article>
      </div>
      <footer>Les réponses viennent d'un modèle de langage et peuvent être fausses.</footer>
    </template>
  </main>
</template>
