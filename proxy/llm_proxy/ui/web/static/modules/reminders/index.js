// @ts-check
/* Le module RAPPELS : une partie de Configuration, les rappels du compte. */
import { lazy } from "../../lib/lazy.js";

export default {
  id: "reminders",
  label: "Rappels",
  config: { component: lazy(() => import("./RemindersPart.vue")) },
};
