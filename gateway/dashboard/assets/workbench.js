import { action, api, badge, button, card, date, el, field, form, input, muted, number, pager, query, row, select, table } from "./ui.js";
import { chatPrompt, loadChat, readChatValue, saveChat, streamChat, writeChatValue } from "./chat.js?v=2";

export async function usage(context) {
  const summaryBox = el("div", { class: "stack" });
  const historyBox = el("div", { class: "stack" });
  const scope = context.profile.role === "admin"
    ? select("scope", [["own", "My usage"], ["all", "All users"], ...(context.userScope
      ? [["user", context.userScope.email]] : [])]) : null;
  if (scope && context.userScope) scope.value = "user";
  const filters = form(context, "Apply filters", async () => refresh(), row(
    scope && field("Scope", scope),
    field("From (local time)", input("start", "datetime-local")),
    field("To (exclusive)", input("end", "datetime-local")),
    field("Status", select("status", [["", "All"], ["success", "Succeeded"], ["failed", "Failed"], ["running", "Running"]])),
  ));
  context.view.append(card("Date range and scope", filters), summaryBox, card("Request history", historyBox));
  let revision = 0;
  async function refresh() {
    const revisionAtStart = ++revision;
    const values = new FormData(filters);
    const period = Object.fromEntries(["start", "end"].map((key) => {
      const value = values.get(key);
      return [key, value ? new Date(value).toISOString() : ""];
    }));
    if (period.start && period.end && period.start >= period.end) throw new Error("From must be earlier than To.");
    const selected = values.get("scope");
    const prefix = selected === "all" || selected === "user" ? "/admin/usage" : "/usage";
    const params = { ...period, status: values.get("status"), user_id: selected === "user" ? context.userScope.id : null };
    const active = () => context.active() && revision === revisionAtStart;
    summaryBox.replaceChildren(muted("Loading usage…"));
    historyBox.replaceChildren(muted("Loading requests…"));
    async function history(cursors) {
      const data = await api(`${prefix}/requests?${query({ ...params, limit: 15, cursor: cursors.at(-1) })}`);
      if (!active()) return;
      historyBox.replaceChildren(table("Requests in the selected range",
        ["Started", "Model", "Status", "Actual tokens", "Reserved tokens", "Charged tokens", "Latency (ms)", "TTFT (ms)"],
        data.items.map((item) => [date(item.started_at), `${item.provider} / ${item.model}`, badge(item.status),
          number(item.actual_usage?.total_tokens), number(item.reservation?.total_tokens), number(item.charged_tokens),
          number(item.total_latency_ms), number(item.time_to_first_token_ms)])),
        pager(context, cursors.length > 1 ? () => history(cursors.slice(0, -1)) : null,
          data.next_cursor ? () => history([...cursors, data.next_cursor]) : null));
    }
    const [stats] = await Promise.all([api(`${prefix}/statistics?${query(params)}`), history([null])]);
    if (!active()) return;
    const data = stats.summary;
    const tiles = el("div", { class: "cards" }, [
      ["Requests", data.requests], ["Failed", data.failed], ["Actual tokens", data.actual_total_tokens],
      ["Reserved tokens", data.reserved_total_tokens], ["Charged tokens", data.charged_tokens],
      ["Mean latency (ms)", data.average_latency_ms], ["Mean tokens/s", data.average_tokens_per_second],
    ].map(([label, amount]) => el("section", { class: "card" }, muted(label), el("p", { class: "value" }, number(amount)))));
    summaryBox.replaceChildren(tiles);
    if (data.unknown_charge_requests) {
      summaryBox.append(muted(`${number(data.unknown_charge_requests)} requests have unknown charges. Known subtotal ${number(data.known_charged_tokens)} tokens.`));
    }
    const showUsers = prefix === "/admin/usage";
    summaryBox.append(
      card("Usage by model", table("Model totals", ["Provider", "Model", ...(showUsers ? ["Distinct users"] : []),
        "Requests", "Failed", "Charged tokens"],
        stats.by_model.map(({ provider, model, summary, distinct_users }) =>
          [provider, model, ...(showUsers ? [number(distinct_users, 0)] : []),
            number(summary.requests), number(summary.failed), number(summary.charged_tokens)])),
        stats.more_models ? muted("Showing the first 50 model groups. Narrow the date range to inspect fewer groups.") : null));
    if (stats.by_api_key.length) {
      summaryBox.append(card("Usage by API key", table("Key totals", ["API key ID", "Requests", "Failed", "Charged tokens"],
        stats.by_api_key.map(({ api_key_id, summary }) =>
          [api_key_id ?? "Session requests", number(summary.requests), number(summary.failed), number(summary.charged_tokens)])),
        stats.more_api_keys ? muted("Showing the first 50 key groups. Narrow the date range to inspect fewer groups.") : null));
    }
    if (stats.quotas) {
      const q = stats.quotas;
      const quota = (name, value) => [name, number(value.used), number(value.limit), number(value.remaining)];
      const windows = [
        ["Daily", q.daily], ["Monthly", q.monthly],
        ["OpenAI daily", q.openai?.daily], ["OpenAI monthly", q.openai?.monthly],
      ];
      summaryBox.append(card("Current quotas", table("Quota usage", ["Window", "Used", "Limit", "Remaining"], [
        ...windows.filter(([, item]) => item).flatMap(([label, item]) =>
          [quota(`${label} requests`, item.requests), quota(`${label} tokens`, item.tokens)]),
        quota("Rolling requests", q.rolling_requests), quota("Concurrent requests", q.concurrent_requests),
      ]), muted("Daily and monthly quota windows use UTC.")));
    }
  }
  await refresh();
}

export async function infer(context) {
  const { models } = await api("/models");
  if (!context.active()) return;
  if (!models.length) {
    context.view.append(card("Available models", muted("Your account has no enabled models.")));
    return;
  }
  const choice = select("model", models.map((model, index) => [index, `${model.model_id} · ${model.provider}`]));
  const maxTokens = input("max_tokens", "number", { required: true, min: 1 });
  const prompt = el("textarea", { name: "prompt", required: true, maxlength: 10000 });
  const key = input("key", "password", { autocomplete: "off", spellcheck: "false" });
  const keyField = el("div", { class: "stack" }, field("Your OpenAI API key", key),
    muted("OpenAI bills your account. The key stays in this form until you switch models or leave Chat."));
  const temperature = input("temperature", "number", { min: 0, max: 2, step: "any", value: 0.2 });
  const temperatureField = field("Temperature", temperature);
  const effort = select("reasoning_effort", [["none", "None"], ["low", "Low"], ["medium", "Medium"]]);
  const effortField = field("Reasoning", effort);
  const transcript = el("div", { class: "chat-log stack", role: "log", "aria-label": "Conversation" });
  const clear = button("Clear conversation", { class: "secondary" });
  let history = [];
  const storageKey = (model) => `workbench-chat:${context.profile.user_id}:${model.provider}:${model.model_id}`;
  const selectedModelKey = `workbench-chat:selected:${context.profile.user_id}`;
  const savedModel = readChatValue(selectedModelKey);
  const selectedIndex = models.findIndex((model) => storageKey(model) === savedModel);
  if (selectedIndex >= 0) choice.value = String(selectedIndex);
  function renderHistory() {
    transcript.replaceChildren(...history.flatMap(({ message, answer }) => [
      el("article", { class: "chat-message chat-user" }, el("h3", {}, "You"), el("pre", {}, message)),
      el("article", { class: "chat-message" }, el("h3", {}, "Assistant"), el("pre", {}, answer)),
    ]));
    if (!history.length) transcript.append(muted("Send a message to start the conversation."));
    transcript.scrollTop = transcript.scrollHeight;
    clear.disabled = !history.length;
  }
  function modelChanged() {
    const model = models[Number(choice.value)];
    const external = model.provider === "openai";
    keyField.hidden = !external;
    key.required = external;
    key.value = "";
    temperatureField.hidden = external;
    effortField.hidden = !external;
    maxTokens.min = external ? 16 : 1;
    maxTokens.max = model.max_output_tokens ?? 2048;
    maxTokens.value = Math.min(256, Number(maxTokens.max));
    writeChatValue(selectedModelKey, storageKey(model));
    history = loadChat(storageKey(model));
    renderHistory();
  }
  choice.addEventListener("change", modelChanged);
  clear.addEventListener("click", () => {
    history = [];
    saveChat(storageKey(models[Number(choice.value)]), history);
    renderHistory();
    prompt.focus();
  });
  modelChanged();
  const request = form(context, "Send message", async (values) => {
    const model = models[Number(values.get("model"))];
    const external = model.provider === "openai";
    const headers = external ? { "X-OpenAI-API-Key": key.value.trim() } : {};
    const message = values.get("prompt").trim();
    if (!message) return;
    const outputTokens = Number(values.get("max_tokens"));
    const requestBody = {
      model: model.model_id, provider: model.provider,
      prompt: chatPrompt(history, message, model.context_tokens, outputTokens),
      parameters: { max_tokens: outputTokens, ...(external
        ? { reasoning_effort: values.get("reasoning_effort") } : { temperature: Number(values.get("temperature")) }) },
    };
    const answer = el("pre", {}, "Waiting for response…");
    const metrics = muted("");
    transcript.append(el("article", { class: "chat-message chat-user" }, el("h3", {}, "You"), el("pre", {}, message)),
      el("article", { class: "chat-message" }, el("h3", {}, "Assistant"), answer, metrics));
    transcript.scrollTop = transcript.scrollHeight;
    choice.disabled = clear.disabled = prompt.disabled = true;
    try {
      const result = external
        ? await api("/v1/inference", { method: "POST", body: requestBody, headers })
        : await streamChat(requestBody, (text) => {
          if (!context.active()) return;
          answer.textContent = text;
          transcript.scrollTop = transcript.scrollHeight;
        });
      const reply = result.answer || "The model returned no visible text.";
      history = [...history, { message, answer: reply }].slice(-12);
      saveChat(storageKey(model), history);
      if (!context.active()) return;
      answer.textContent = reply;
      metrics.textContent = `Actual tokens ${number(result.usage.total_tokens)} · Latency ${number(result.metrics.total_latency_ms)} ms`;
      prompt.value = "";
      transcript.scrollTop = transcript.scrollHeight;
    } catch (error) {
      if (context.active()) renderHistory();
      throw error;
    } finally {
      choice.disabled = prompt.disabled = false;
      clear.disabled = !history.length;
      if (context.active()) prompt.focus();
    }
  }, row(field("Model", choice), field("Maximum output tokens", maxTokens), temperatureField, effortField),
  keyField, field("Message", prompt));
  context.view.append(card("Conversation", muted("This browser saves the last 12 exchanges for each model."),
    row(clear, context.profile.is_demo ? null : el("a", { href: "#api-keys" }, "Manage hosted API keys")), transcript, request));
}
