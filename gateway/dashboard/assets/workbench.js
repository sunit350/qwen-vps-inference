import { action, api, badge, card, date, el, field, form, input, muted, number, pager, query, row, select, table } from "./ui.js";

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
    summaryBox.append(
      card("Usage by model", table("Model totals", ["Provider", "Model", "Requests", "Failed", "Charged tokens"],
        stats.by_model.map(({ provider, model, summary }) =>
          [provider, model, number(summary.requests), number(summary.failed), number(summary.charged_tokens)])),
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
  const keyField = field("OpenAI API key", key);
  const temperature = input("temperature", "number", { min: 0, max: 2, step: "any", value: 0.2 });
  const temperatureField = field("Temperature", temperature);
  const effort = select("reasoning_effort", [["none", "None"], ["low", "Low"], ["medium", "Medium"]]);
  const effortField = field("Reasoning", effort);
  const output = card("Response", muted("Submit a prompt to run inference."));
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
  }
  choice.addEventListener("change", modelChanged);
  modelChanged();
  const request = form(context, "Run inference", async (values) => {
    const model = models[Number(values.get("model"))];
    const external = model.provider === "openai";
    const headers = external ? { "X-OpenAI-API-Key": key.value } : {};
    key.value = "";
    const requestBody = {
      model: model.model_id, provider: model.provider, prompt: values.get("prompt"),
      parameters: { max_tokens: Number(values.get("max_tokens")), ...(external
        ? { reasoning_effort: values.get("reasoning_effort") } : { temperature: Number(values.get("temperature")) }) },
    };
    output.replaceChildren(el("h2", {}, "Response"), muted("Inference in progress…"));
    try {
      const result = await api("/v1/inference", { method: "POST", body: requestBody, headers });
      if (!context.active()) return;
      output.replaceChildren(el("h2", {}, "Response"), el("pre", {}, result.answer || "The model returned no visible text."),
        muted(`Actual tokens ${number(result.usage.total_tokens)} · Latency ${number(result.metrics.total_latency_ms)} ms`));
    } catch (error) {
      if (context.active()) output.replaceChildren(el("h2", {}, "Response"), muted("Inference failed."));
      throw error;
    }
  }, row(field("Model", choice), field("Maximum output tokens", maxTokens), temperatureField, effortField),
  keyField, field("Prompt", prompt));
  context.view.append(card("Run model", request), output);
}
