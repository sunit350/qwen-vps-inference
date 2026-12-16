import { RequestError } from "./ui.js";

export function readChatValue(key) {
  try {
    const saved = localStorage.getItem(key);
    if (saved !== null) return saved;
  } catch {
    // Fall back to the tab when persistent storage is blocked.
  }
  try {
    const legacy = sessionStorage.getItem(key);
    if (legacy !== null) writeChatValue(key, legacy);
    return legacy;
  } catch {
    return null;
  }
}

export function writeChatValue(key, value) {
  try {
    localStorage.setItem(key, value);
    try { sessionStorage.removeItem(key); } catch { /* Tab storage can be disabled. */ }
    return;
  } catch {
    // Keep chat usable when persistent storage is unavailable.
  }
  try { sessionStorage.setItem(key, value); } catch { /* Both stores can be disabled. */ }
}

export function loadChat(key) {
  try {
    const turns = JSON.parse(readChatValue(key) ?? "[]");
    return Array.isArray(turns) ? turns.slice(-12).filter((turn) =>
      typeof turn?.message === "string" && typeof turn.answer === "string") : [];
  } catch {
    return [];
  }
}

export function saveChat(key, turns) {
  writeChatValue(key, JSON.stringify(turns.slice(-12)));
}

export function chatPrompt(history, message, contextTokens, outputTokens) {
  // Use a conservative byte budget for transcripts. The gateway tokenizes the full prompt.
  const budget = contextTokens == null ? 8000 : Math.max(0, contextTokens - outputTokens - 192);
  const encoder = new TextEncoder();
  const next = `User: ${message}\nAssistant:`;
  let transcript = "";
  for (const turn of [...history].reverse()) {
    const candidate = `User: ${turn.message}\nAssistant: ${turn.answer}\n\n${transcript}`;
    if (encoder.encode(candidate + next).length > budget) break;
    transcript = candidate;
  }
  if (!transcript && history.length) {
    const room = budget - encoder.encode(`User: \nAssistant: \n\n${next}`).length;
    if (room >= 64) {
      const { message: previous, answer } = history.at(-1);
      const clip = (value, bytes) => new TextDecoder().decode(encoder.encode(value).slice(0, bytes), { stream: true });
      const userText = clip(previous, Math.floor(room / 2));
      const reply = clip(answer, room - encoder.encode(userText).length);
      transcript = `User: ${userText}\nAssistant: ${reply}\n\n`;
    }
  }
  return transcript ? transcript + next : message;
}

export async function streamChat(body, onText) {
  const response = await fetch("/v1/inference/stream", {
    method: "POST", cache: "no-store", credentials: "same-origin", redirect: "error",
    headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  if (!response.ok) {
    const payload = await response.json().catch(() => null);
    throw new RequestError(response.status, payload?.detail);
  }
  if (!response.body) throw new Error("The response stream is unavailable.");
  let buffer = "";
  let answer = "";
  for await (const chunk of response.body.pipeThrough(new TextDecoderStream())) {
    buffer += chunk;
    let boundary;
    while ((boundary = buffer.indexOf("\n\n")) !== -1) {
      const event = buffer.slice(0, boundary);
      buffer = buffer.slice(boundary + 2);
      const [type, data] = event.split("\n", 2);
      if (!data?.startsWith("data: ")) continue;
      const payload = JSON.parse(data.slice(6));
      if (type === "event: error") throw new RequestError(payload.status, payload.detail);
      if (type === "event: complete") return { ...payload, answer };
      if (type === "event: delta") {
        answer += payload.text;
        onText(answer);
      }
    }
  }
  throw new Error("The response stream ended before it completed.");
}
