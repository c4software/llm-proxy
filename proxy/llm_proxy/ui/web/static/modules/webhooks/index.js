// @ts-check
/*
  Le module WEBHOOKS : une partie de Configuration, les entrants et les
  sortants du compte.
*/
import { lazy } from "../../lib/lazy.js";

export default {
  id: "webhooks",
  label: "Webhooks",
  config: {
    component: lazy(() => import("./WebhooksPart.vue")),
    props: (/** @type {any} */ { chat }) => ({ tools: (chat || {}).tools || [] }),
  },
};
