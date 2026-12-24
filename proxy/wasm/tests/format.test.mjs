// Les formats d'affichage de la page (web/static/lib/format.js).
import { test } from "vitest";
import assert from "node:assert/strict";
import { clock, minutesText, speed, timeLeft, titleOf } from "../../llm_proxy/ui/web/static/lib/format.js";

test("clock : minutes et secondes, arrondies d'abord (jamais « :60 »)", () => {
  for (const [s, want] of [[0, "0:00"], [5.2, "0:05"], [59.4, "0:59"], [59.6, "1:00"],
                           [119.5, "2:00"], [176.2, "2:56"], [-3, "0:00"]]) {
    assert.equal(clock(s), want, String(s));
  }
});

test("le temps restant s'écrit comme le proxy : à la minute supérieure, en secondes entières", () => {
  for (const [minutes, text] of [[45.1, "46 min"], [59.01, "1 h 00"], [0.01, "1 min"], [0, "0 min"],
    [192, "3 h 12"], [1500, "25 h 00"], [-3, "0 min"]]) {
    assert.equal(minutesText(minutes), text, String(minutes));
  }
  for (const [seconds, text] of [[1200.4, "20 min"], [1199.6, "20 min"], [59 * 60 + 1, "1 h 00"],
    [0.5, "0 min"], [-5, "0 min"]]) {
    assert.equal(timeLeft(seconds), text, String(seconds));
  }
});

test("une vitesse : entière dès 10 tok/s, une décimale en dessous, rien si elle est inconnue", () => {
  for (const [n, want] of [[45.3, "45 tok/s"], [10, "10 tok/s"], [9.96, "10 tok/s"], [6.24, "6,2 tok/s"], [null, ""], [undefined, ""]]) {
    assert.equal(speed(n), want, String(n));
  }
});

test("le titre tiré d'un premier message tient sur une ligne, 60 caractères", () => {
  for (const [text, title] of [["  Fais\n\n f().  ", "Fais f()."],
                               ["a".repeat(61), "a".repeat(60) + "…"],
                               ["a ".repeat(30) + "\n".repeat(10), ("a ".repeat(30)).trim()]]) {
    assert.equal(titleOf(text), title, JSON.stringify(text));
  }
});
