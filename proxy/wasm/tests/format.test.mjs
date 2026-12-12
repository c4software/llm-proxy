// Les formats d'affichage de la page (web/static/lib/format.js).
import { test } from "vitest";
import assert from "node:assert/strict";
import { clock } from "../../llm_proxy/ui/web/static/lib/format.js";

test("clock : minutes et secondes, arrondies d'abord (jamais « :60 »)", () => {
  for (const [s, want] of [[0, "0:00"], [5.2, "0:05"], [59.4, "0:59"], [59.6, "1:00"],
                           [119.5, "2:00"], [176.2, "2:56"], [-3, "0:00"]]) {
    assert.equal(clock(s), want, String(s));
  }
});
