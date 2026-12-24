// La puce d'un appel d'outil (chat/ToolCall.vue) et la lecture de ses
// arguments pendant qu'ils s'écrivent (lib/partialjson.js, partialObject).
import "./setup.mjs";
import { test } from "vitest";
import assert from "node:assert/strict";
import * as Vue from "vue";
import { renderToString } from "vue/server-renderer";
import { callArguments, partialObject } from "../../llm_proxy/ui/web/static/lib/partialjson.js";

const { default: ToolCall } = await import("../../llm_proxy/ui/web/static/chat/ToolCall.vue");

/** Le HTML de la puce, dépliée ou non. */
function html(c, open = true) {
  const chip = { ...ToolCall, setup(props, ctx) {
    const s = ToolCall.setup(props, ctx);
    s.open.value = open;
    return s;
  } };
  return renderToString(Vue.createSSRApp({ render: () => Vue.h(chip, { c }) }));
}

test("une puce se déplie à tout moment : pendant l'écriture, pendant l'exécution, une fois finie", async () => {
  const c = { id: "1", name: "linux", status: "writing", chars: 30, arguments: '{"command":"python3 - <<EOF\\nimport pan' };
  assert.match(await html(c), /<pre>python3 - &lt;&lt;EOF\nimport pan<\/pre>/);
  Object.assign(c, { status: "running", arguments: '{"command":"ls","files":["a.csv"]}' });
  const running = await html(c);
  for (const part of ["<pre>ls</pre>", "a.csv", "à la fin de l'appel"]) {
    assert.ok(running.replaceAll("&#39;", "'").includes(part), `${part} dans ${running}`);
  }
  const done = await html({ ...c, status: "done", chars: 5000, preview: "total 12" });
  assert.match(done, /<pre>ls<\/pre>/);
  assert.match(done, /<pre>total 12\n…<\/pre>/);
  assert.doesNotMatch(await html(c, false), /<pre>/, "repliée, rien n'est calculé");
});

test("partialObject : l'objet lu aussi loin qu'il est écrit, à chaque coupure", () => {
  const whole = { command: 'echo "é\\n"\n', files: ["a", { b: [1, 2] }], n: 12.5, on: true, none: null };
  const raw = JSON.stringify(whole);
  for (let k = 0; k <= raw.length; k++) {
    const got = partialObject(raw.slice(0, k));
    for (const [name, v] of Object.entries(got)) {
      assert.ok(name in whole, `clé « ${name} » à ${k}`);
      if (["string", "number"].includes(typeof v)) assert.ok(String(whole[name]).startsWith(String(v)), `${JSON.stringify(v)} à ${k}`);
    }
  }
  assert.deepEqual(partialObject(raw), whole);
  assert.deepEqual(partialObject('{"code":"print(1'), { code: "print(1" });
  assert.deepEqual(partialObject('{"a":"x","b":"\\u00'), { a: "x", b: "" }, "un échappement coupé");
  for (const other of ["", undefined, "[1,2]", "texte", "null"]) assert.deepEqual(partialObject(other), {}, String(other));
});

test("callArguments : des arguments qui ne sont pas un objet JSON restent lisibles", () => {
  for (const raw of ['print("x")', '{"a":1,}x', '{"code":"une\nligne"}']) {
    const got = callArguments(raw);
    assert.ok(Object.keys(got).length, raw);
  }
  assert.deepEqual(callArguments('print("x")'), { arguments: 'print("x")' });
  for (const none of [undefined, "", "{", "{}", " { } "]) assert.deepEqual(callArguments(none), {}, String(none));
});
