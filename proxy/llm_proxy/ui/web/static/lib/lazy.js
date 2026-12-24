// @ts-check
/*
  Une vue ou une partie de vue lue à sa première ouverture seulement :
  « Chargement… » (Loading.vue) s'affiche si elle tarde.
*/
import { defineAsyncComponent } from "vue";
import Loading from "../Loading.vue";

/** @param {() => Promise<any>} loader */
export const lazy = (loader) => defineAsyncComponent({ loader, loadingComponent: Loading, delay: 150 });
