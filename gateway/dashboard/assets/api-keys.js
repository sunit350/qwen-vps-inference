import { action, api, card, el, field, form, input, muted, row, table } from "./ui.js";

function usageGuide(base) {
  const example = (title, code) => el("details", { class: "stack" },
    el("summary", {}, title), el("pre", { class: "chat-message" }, el("code", {}, code)));

  return card("Use your hosted API key",
    el("ol", {},
      el("li", {}, "Create a key above and copy it when it appears. Keep it private."),
      el("li", {}, "Send it in the ", el("code", {}, "Authorization: Bearer YOUR_API_KEY"), " header."),
      el("li", {}, "Call ", el("code", {}, "GET /models"), " for your approved models, then send a model ID and prompt to ",
        el("code", {}, "POST /v1/inference"), ".")),
    muted("Requests use your account’s approved hosted models and quotas."),
    example("PowerShell 7", `$base = "${base}"
$key = Read-Host "Paste your hosted API key" -MaskInput
$headers = @{ Authorization = "Bearer $key" }

(Invoke-RestMethod "$base/models" -Headers $headers).models |
    Select-Object model_id, provider
$model = Read-Host "Enter a model_id from the list"
$body = @{
    provider = "local"
    model = $model
    prompt = "Write a Python function that adds two numbers."
    parameters = @{ max_tokens = 128 }
} | ConvertTo-Json

$result = Invoke-RestMethod "$base/v1/inference" -Method Post -Headers $headers -ContentType "application/json" -Body $body
$result.answer`),
    example("Python with LangChain", `# Install with: pip install langchain-core httpx
from getpass import getpass

import httpx
from langchain_core.runnables import RunnableLambda

base = "${base}"
key = getpass("Hosted API key: ")
headers = {"Authorization": f"Bearer {key}"}

catalog = httpx.get(f"{base}/models", headers=headers, timeout=30)
catalog.raise_for_status()
for model in catalog.json()["models"]:
    print(model["model_id"])
model_id = input("Enter a model_id from the list: ").strip()

def infer(prompt: str) -> str:
    response = httpx.post(
        f"{base}/v1/inference",
        headers=headers,
        json={
            "provider": "local",
            "model": model_id,
            "prompt": prompt,
            "parameters": {"max_tokens": 128},
        },
        timeout=120,
    )
    response.raise_for_status()
    return response.json()["answer"]

print(RunnableLambda(infer).invoke("Write a Python function that adds two numbers."))`),
    muted("If you get 401, check that the key is active and copied in full. If a model is missing from the list, ask your admin about access."));
}

export function keyTable(context, keys, revoke) {
  return table("API keys", ["Name", "Prefix", "Status", "Expires", "Action"], keys.map((key) => {
    const status = !key.is_active || key.revoked_at ? "Revoked"
      : key.expires_at && Date.parse(key.expires_at) <= Date.now() ? "Expired" : "Active";
    return [key.name, key.key_prefix, status,
      key.expires_at ? new Date(key.expires_at).toLocaleDateString() : "No expiry",
      status === "Active" ? action(context, "Revoke", () => revoke(key), {
        class: "secondary", "aria-label": `Revoke ${key.name}`,
      }) : null];
  }), "No API keys.");
}

export async function apiKeys(context) {
  const notice = el("div", { class: "stack", role: "status" });
  const listing = el("div", { class: "stack" });
  const create = form(context, "Create API key", async (values, formNode) => {
    notice.replaceChildren();
    const key = await api("/auth/api-keys", {
      method: "POST",
      body: { name: values.get("name"), expires_in_days: Number(values.get("expires_in_days")) },
    });
    if (!context.active()) return;
    notice.replaceChildren(el("p", {}, "Copy this key now. The full key is shown once."),
      el("pre", {}, key.api_key), action(context, "Hide key", () => notice.replaceChildren(),
        { class: "secondary" }));
    formNode.reset();
    await load();
  }, row(field("Key name", input("name", "text", { required: true, maxlength: 100 })),
    field("Expires in days", input("expires_in_days", "number", { required: true, min: 1, max: 365, value: 90 }))));

  async function load() {
    const { keys } = await api("/auth/api-keys");
    if (!context.active()) return;
    listing.replaceChildren(keyTable(context, keys, async (key) => {
      await api(`/auth/api-keys/${key.id}`, { method: "DELETE" });
      notice.replaceChildren();
      await load();
    }));
  }

  context.view.append(card("Create a key", create, notice),
    usageGuide(location.origin), card("Manage keys", listing));
  await load();
}
