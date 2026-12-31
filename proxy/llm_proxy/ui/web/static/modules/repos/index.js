// @ts-check
/* Le module DÉPÔTS : une partie de Configuration, les sources du compte. */
import { lazy } from "../../lib/lazy.js";

export default {
  id: "repos",
  label: "Dépôts",
  config: { component: lazy(() => import("./ReposPart.vue")) },
};
