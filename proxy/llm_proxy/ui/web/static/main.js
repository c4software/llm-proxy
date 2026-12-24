// @ts-check
/*
  L'entrée de la page (index.html) : l'application (App.vue), et le chat,
  qu'elle nomme sans l'importer.
*/
import { createApp } from "vue";
import App from "./App.vue";
import ChatPanel from "./chat/ChatPanel.vue";

createApp(App)
  .component("chat-panel", ChatPanel)
  .mount("#app");
