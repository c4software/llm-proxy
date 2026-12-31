// @ts-check
/*
  Le module SOLUTIONS : ce que l'outil `solution` a gardé, une partie de la
  vue Connaissances.
*/
import { lazy } from "../../lib/lazy.js";

export default {
  id: "solutions",
  label: "Solutions",
  part: { tool: "solution", component: lazy(() => import("./SolutionsPart.vue")) },
};
