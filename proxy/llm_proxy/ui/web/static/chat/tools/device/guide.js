// @ts-check
/*
  Le GUIDAGE À L'ÉCRAN : le modèle voit l'écran partagé et montre à
  l'utilisateur, une étape à la fois, quoi faire. Il n'agit pas lui-même.

    screen_look   une image de l'écran ; la première fois, une carte
                  demande le partage (gardé ouvert, screenshare.js)
    screen_guide  une étape : la consigne et la zone à viser, dans la
                  fenêtre flottante et dans le fil (GuideCard) ; la carte
                  attend Fait, Bloqué ou Arrêter, et rend l'image d'après
*/
import { TOOL, FAMILY, PageTool, defineFamily, failure, refused, REFUSE, reasonOf, oneLine } from "../contract.js";
import { hasMedia, imageName } from "./media.js";
import { session, sharing, start, end, look, float, follow } from "./screenshare.js";
import GuideCard from "./GuideCard.vue";
import GuidePanel from "./GuidePanel.vue";

/** @typedef {import("../contract.js").Card} Card */
/** @typedef {import("../contract.js").Ctx} Ctx */

const NOT_SHARING = "le partage d'écran est arrêté : screen_look le redemande à l'utilisateur.";

/** Une image de l'écran pour le modèle, avec ce qu'il lui faut pour viser.
 * @param {string} lead @param {number} maxSide */
async function seen(lead, maxSide) {
  const { image, width, height } = await look(maxSide);
  return { result: `${lead} Image de l'écran : ${width}×${height} pixels ; les coordonnées de screen_guide sont dans cette image.`,
           image, name: imageName("ecran") };
}

/** Un nombre du modèle → un entier, ou null (absent, vide, pas un nombre).
 * @param {any} v */
const int = (v) => (typeof v === "number" && Number.isFinite(v) ? Math.round(v) : null);

/** La zone à entourer, rognée à l'image, en fractions de l'image ; null si
 * elle est incomplète, vide ou hors de l'image.
 * @param {any} a @param {number} width @param {number} height */
function area(a, width, height) {
  const [x, y, w, h] = [int(a.x), int(a.y), int(a.width), int(a.height)];
  if (x === null || y === null || w === null || h === null) return null;
  const left = Math.max(0, x), top = Math.max(0, y);
  const right = Math.min(width, x + w), bottom = Math.min(height, y + h);
  if (right <= left || bottom <= top) return null;
  return { left: left / width, top: top / height, width: (right - left) / width, height: (bottom - top) / height };
}

class ScreenLook extends PageTool {
  constructor() {
    super({ name: TOOL.SCREEN_LOOK });
  }

  /** @override @param {any} args @param {Ctx} [ctx] */
  waits(args, ctx) { return !sharing(ctx && ctx.conv && ctx.conv.id); }

  /** @override @param {any} args @param {Ctx} ctx */
  run(args, ctx) {
    if (!sharing(ctx.conv && ctx.conv.id)) return failure(NOT_SHARING);
    return seen("L'écran actuel.", this.settings.max_side);
  }

  /** @override @param {any} args */
  prepare(args) { return reasonOf(args); }
  /** @override @param {string} convId */
  forget(convId) { if (session.conv === convId) end(); }
  /** @override @param {any} a */
  summary(a) { return a.reason || ""; }

  /** @override @param {Card} w */
  view(w) {
    return {
      title: "Le modèle demande à voir votre écran", detail: w.reason,
      note: w.note || "Le partage reste ouvert : le modèle prend une image quand il en a besoin, "
        + "jusqu'à ce que vous l'arrêtiez.",
      actions: [{ id: "share", label: "Partager l'écran", primary: true }, REFUSE],
    };
  }

  /** @override @param {Card} w @param {string} action @param {Ctx} ctx */
  async act(w, action, ctx) {
    if (action === "refuse") return refused("de partager son écran");
    w.note = "";
    try {
      await start(ctx.conv.id);   // pendant le clic : le sélecteur part avant toute attente
      follow(ctx);
    } catch (e) {
      w.note = e.name === "NotAllowedError" || e.name === "AbortError" ? "partage refusé ou annulé." : e.message;
      return null;
    }
    try {
      return await seen("L'utilisateur partage son écran.", this.settings.max_side);
    } catch (e) {
      end();          // pas d'image : le partage ne reste pas ouvert derrière la carte
      throw e;
    }
  }
}

class ScreenGuide extends PageTool {
  constructor() {
    super({ name: TOOL.SCREEN_GUIDE, component: GuideCard });
  }

  /** @override */
  waits() { return true; }

  /** @override @param {any} args @param {Ctx} [ctx] */
  prepare(args, ctx) {
    const instruction = String(args.instruction || "").trim().slice(0, 600);
    if (!instruction) return { error: failure("`instruction` attendue.") };
    if (!sharing(ctx && ctx.conv && ctx.conv.id)) return { error: failure(NOT_SHARING) };
    return { instruction, shot: session.shot, area: area(args, session.width, session.height), comment: "" };
  }

  /** @override @param {any} a */
  summary(a) { return oneLine(a.instruction); }
  /** @override @param {Card} w */
  notice(w) { return w.instruction; }

  /** @override @param {Card} w @param {string} action @param {Ctx} ctx */
  async act(w, action, ctx) {
    if (action === "float") {
      await float(GuidePanel, ctx.conv && ctx.conv.id);
      return null;
    }
    const comment = String(w.comment || "").trim().slice(0, 1000);
    const said = comment ? ` Son commentaire : « ${comment} ».` : "";
    if (action === "stop") {
      end();
      return { result: `L'utilisateur a arrêté le guidage ; le partage d'écran est coupé.${said}` };
    }
    const lead = action === "stuck" ? `L'utilisateur est bloqué à cette étape.${said}`
      : `L'utilisateur dit avoir fait l'étape.${said}`;
    const stopped = { result: `${lead} Mais ${NOT_SHARING}` };
    if (!sharing(ctx.conv && ctx.conv.id)) return stopped;
    try {
      const got = await seen(lead, this.settings.max_side);
      follow(ctx, w.instruction, action === "stuck");   // la réponse reprend d'ici
      return got;
    } catch (e) {
      if (!sharing(ctx.conv && ctx.conv.id)) return stopped;   // coupé pendant la prise
      throw e;
    }
  }
}

export const FAMILIES = [defineFamily({
  key: FAMILY.SCREEN_GUIDE,
  available: () => hasMedia("getDisplayMedia"),
  tools: [new ScreenLook(), new ScreenGuide()],
})];
