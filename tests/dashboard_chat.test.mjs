import assert from "node:assert/strict";
import test from "node:test";
import { chatPrompt, loadChat, saveChat, streamChat } from "../gateway/dashboard/assets/chat.js";

test("follow-ups use recent turns and retain the complete new message", () => {
  const history = [
    { message: "x".repeat(900), answer: "old" },
    { message: "Remember the word pine", answer: "Pine" },
  ];
  assert.equal(chatPrompt(history, "What word?", 512, 64),
    "User: Remember the word pine\nAssistant: Pine\n\nUser: What word?\nAssistant:");
  assert.equal(chatPrompt(history, "What word?", 256, 64), "What word?");
});

test("tab history is bounded and scoped to the supplied account and model key", () => {
  const store = new Map();
  globalThis.sessionStorage = {
    getItem: (key) => store.get(key),
    setItem: (key, value) => store.set(key, value),
    removeItem: (key) => store.delete(key),
  };
  const turns = Array.from({ length: 14 }, (_, i) => ({ message: String(i), answer: "ok" }));
  saveChat("account:model", turns);
  assert.deepEqual(loadChat("account:model"), turns.slice(-12));
  assert.deepEqual(loadChat("other:model"), []);
  saveChat("account:model", []);
  assert.deepEqual(loadChat("account:model"), []);
});

test("chat assembles fragmented deltas and requires a complete event", async (t) => {
  const encoder = new TextEncoder();
  const chunks = [
    'event: delta\ndata: {"text":"Pi',
    'ne"}\n\nevent: delta\ndata: {"text":"!"}\n\n',
  ];
  function response(parts) {
    return new Response(new ReadableStream({
      start(controller) {
        for (const part of parts) controller.enqueue(encoder.encode(part));
        controller.close();
      },
    }));
  }
  const fetch = t.mock.method(globalThis, "fetch", async () =>
    response([...chunks, 'event: complete\ndata: {"usage":{"total_tokens":12}}\n\n']));
  const received = [];
  assert.deepEqual(await streamChat({}, (text) => received.push(text)), {
    answer: "Pine!", usage: { total_tokens: 12 },
  });
  assert.deepEqual(received, ["Pine", "Pine!"]);
  fetch.mock.mockImplementation(async () => response(chunks));
  await assert.rejects(streamChat({}, () => {}), /before it completed/);
});
