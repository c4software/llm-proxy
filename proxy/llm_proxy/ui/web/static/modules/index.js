// @ts-check
/*
  Les MODULES de la page : une fonction qui s'ajoute à l'application sans
  que celle-ci la connaisse. Un dossier par module, avec ses composants,
  son JS et son CSS ; son index.js le DÉCLARE, sa ligne ici l'INSCRIT, et
  celles de index.css donnent ses styles.

  Une déclaration : `id` (l'adresse #<id>, et la clé de /ui/session qui dit
  si le module est ouvert à ce compte), `label`, et les endroits où il se
  montre, un au moins :

    tab    un ONGLET du menu (App.vue, useTabs.js) :
             icon       le tracé de son icône (24 × 24)
             component  la vue ; elle reçoit `active` (affichée ou non) et
                        ce que rend `props`, et émet `unauthorized`
             props      (session) → ce que la vue reçoit, ou rien : pas
                        d'onglet pour ce compte. Rendu tout de suite, ou
                        promis (la page n'attend pas)
             missing    ce que dit l'adresse de l'onglet quand il n'y est pas
    part   une PARTIE de la vue Connaissances (knowledge/parts.js) :
             tool       l'outil qui l'alimente ([tools.<tool>])
             component  voir knowledge/parts.js
    panel  un PANNEAU latéral du chat (chat/ChatPanel.vue) :
             icon, title  son bouton dans l'en-tête du chat
             tool       l'outil dont un appel fait relire le panneau
             component  il reçoit `compact` et `stamp` (qui change quand il
                        faut relire), et émet `close`
    config  une PARTIE de Configuration (config/ConfigPanel.vue) :
             component  la partie
             props      (session) → ce qu'elle reçoit ; sans : rien
*/
import decision from "./decision/index.js";
import memory from "./memory/index.js";
import music from "./music/index.js";
import reminders from "./reminders/index.js";
import repos from "./repos/index.js";
import solutions from "./solutions/index.js";
import webhooks from "./webhooks/index.js";

/**
 * @typedef {{icon: string, component: any, missing: string,
 *   props: (session: any) => object | null | undefined | Promise<object | null>}} Tab
 * @typedef {{tool: string, component: any}} Part
 * @typedef {{icon: string, title: string, tool: string, component: any}} Panel
 * @typedef {{component: any, props?: (session: any) => object}} Config
 * @typedef {{id: string, label: string, tab?: Tab, part?: Part, panel?: Panel, config?: Config}} Module
 */

/** Dans l'ordre où la page les montre. @type {Module[]} */
export const MODULES = [music, decision, memory, solutions, webhooks, reminders, repos];

export const TABS = MODULES.filter((m) => m.tab);
export const PARTS = MODULES.filter((m) => m.part);
export const PANELS = MODULES.filter((m) => m.panel);
export const CONFIGS = MODULES.filter((m) => m.config);
