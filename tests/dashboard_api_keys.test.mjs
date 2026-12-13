import assert from "node:assert/strict";
import test from "node:test";
import { apiKeys } from "../gateway/dashboard/assets/api-keys.js";

class Element {
  constructor(tag) {
    this.tag = tag;
    this.children = [];
    this.attributes = {};
    this.events = {};
  }
  setAttribute(name, value) { this.attributes[name] = value; }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
  addEventListener(name, callback) { this.events[name] = callback; }
  reset() {}
}

function* descendants(element) {
  yield element;
  for (const child of element.children) {
    if (child instanceof Element) yield* descendants(child);
  }
}

test("hosted key appears once and can be revoked", async (t) => {
  t.mock.method(globalThis, "fetch", async (path, options) => {
    assert.match(path, /^\/auth\/api-keys(?:\/1)?$/);
    if (options.method === "POST") {
      assert.deepEqual(JSON.parse(options.body), { name: "Test", expires_in_days: 90 });
      keys = [{ id: "1", name: "Test", key_prefix: "prefix", is_active: true }];
      return Response.json({ ...keys[0], api_key: "fake-key-value" });
    }
    if (options.method === "DELETE") {
      keys[0].is_active = false;
      return Response.json(keys[0]);
    }
    return Response.json({ keys });
  });
  const formData = globalThis.FormData;
  globalThis.FormData = class {
    get(key) { return { name: "Test", expires_in_days: "90" }[key]; }
  };
  t.after(() => { globalThis.FormData = formData; });
  globalThis.document = { createElement: (tag) => new Element(tag) };
  globalThis.location = { origin: "http://localhost:8001" };
  let keys = [];
  const view = new Element("main");
  await apiKeys({ view, active: () => true, report: (message) => assert.fail(message) });
  const find = (match) => [...descendants(view)].find(match);
  const event = { preventDefault() {} };
  const snippets = [...descendants(view)].filter((element) => element.tag === "details");
  assert.equal(snippets.length, 2);
  for (const snippet of snippets) {
    const example = [...descendants(snippet)].find((element) => element.tag === "code").children[0];
    assert.match(example, /http:\/\/localhost:8001/);
    assert.match(example, /\/models/);
    assert.match(example, /\/v1\/inference/);
    assert.match(example, /Bearer/);
  }
  await find((element) => element.tag === "form").events.submit(event);
  assert.ok(find((element) => element.children.includes("fake-key-value")));
  assert.ok(snippets.every((snippet) => [...descendants(snippet)]
    .every((element) => element.children.every((child) =>
      typeof child !== "string" || !child.includes("fake-key-value")))));
  const revoke = find((element) => element.attributes["aria-label"] === "Revoke Test");
  await revoke.events.click(event);
  assert.ok(find((element) => element.children.includes("Revoked")));
  assert.equal(find((element) => element.children.includes("fake-key-value")), undefined);
});
