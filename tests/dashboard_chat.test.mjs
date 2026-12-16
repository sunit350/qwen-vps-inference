import assert from "node:assert/strict";
import test from "node:test";
import { chatPrompt, loadChat, readChatValue, saveChat, streamChat, writeChatValue } from "../gateway/dashboard/assets/chat.js";

test("follow-ups use recent turns and retain the complete new message", () => {
  const history = [
    { message: "x".repeat(900), answer: "old" },
    { message: "Remember the word pine", answer: "Pine" },
  ];
  assert.equal(chatPrompt(history, "What word?", 512, 64),
    "User: Remember the word pine\nAssistant: Pine\n\nUser: What word?\nAssistant:");
  assert.equal(chatPrompt(history, "What word?", 256, 64), "What word?");
});

test("browser history migrates old tab data and preserves model selection across tabs", () => {
  const storage = (store = new Map()) => ({
    getItem: (key) => store.get(key) ?? null,
    setItem: (key, value) => store.set(key, value),
    removeItem: (key) => store.delete(key),
  });
  globalThis.sessionStorage = storage();
  globalThis.localStorage = storage();
  const legacy = [{ message: "old prompt", answer: "old reply" }];
  sessionStorage.setItem("account:model", JSON.stringify(legacy));
  assert.deepEqual(loadChat("account:model"), legacy);
  writeChatValue("selected:account", "model");
  globalThis.sessionStorage = storage();
  assert.deepEqual(loadChat("account:model"), legacy);
  assert.equal(readChatValue("selected:account"), "model");
  const turns = Array.from({ length: 14 }, (_, i) => ({ message: String(i), answer: "ok" }));
  saveChat("account:model", turns);
  assert.deepEqual(loadChat("account:model"), turns.slice(-12));
  assert.deepEqual(loadChat("other:model"), []);
  saveChat("account:model", []);
  assert.deepEqual(loadChat("account:model"), []);
});

test("an oversized reply retains recent context without breaking Unicode or the new message", () => {
  const prompt = chatPrompt([{ message: "Remember pine", answer: "🌲".repeat(300) }], "What word?", 512, 64);
  assert.match(prompt, /User: Remember pine/);
  assert.match(prompt, /User: What word\?\nAssistant:$/);
  assert.ok(!prompt.includes("\uFFFD"));
  assert.ok(new TextEncoder().encode(prompt).length <= 256);
});

test("a larger context keeps earlier completed exchanges", () => {
  const history = [
    { message: "Earlier detail: pine", answer: "a".repeat(900) },
    { message: "Latest exchange", answer: "b".repeat(1200) },
  ];
  assert.doesNotMatch(chatPrompt(history, "What was the detail?", 2048, 256), /Earlier detail/);
  assert.match(chatPrompt(history, "What was the detail?", 4096, 256), /Earlier detail/);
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
