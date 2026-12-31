<script>
// @ts-check
/*
  Configuration → Webhooks : ceux du compte connecté (/ui/webhooks,
  webhook_routes.py), les entrants (IncomingWebhooks.vue) et les sortants
  (OutgoingWebhooks.vue). Leur état commun : useWebhooks.js.
*/
import { onMounted } from "vue";
import IncomingWebhooks from "./IncomingWebhooks.vue";
import OutgoingWebhooks from "./OutgoingWebhooks.vue";
import { useWebhooks } from "./useWebhooks.js";

export default {
  components: { IncomingWebhooks, OutgoingWebhooks },
  props: { tools: { type: Array, default: () => [] } },    // les outils hébergés du chat
  setup() {
    const hooks = useWebhooks();
    onMounted(hooks.load);
    return { hooks };
  },
};
</script>

<template>
  <div class="config-keys owned">
    <p class="err" v-if="hooks.error" role="status">{{ hooks.error }}</p>
    <incoming-webhooks :hooks="hooks" :tools="tools"></incoming-webhooks>
    <outgoing-webhooks :hooks="hooks"></outgoing-webhooks>
  </div>
</template>
