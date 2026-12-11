import { action, api, badge, card, date, el, field, form, input, muted, number, pager, row, select, table } from "./ui.js";

function comparison(report) {
  const groups = report.comparisons;
  const label = (item) => `${item.model} · variant ${item.variant} · ${item.cache_mode}`;
  const limit = Math.max(1, ...groups.map((item) => item.metrics.total_latency_ms.mean ?? 0));
  const chart = el("figure", { class: "chart" },
    el("figcaption", {}, "Mean latency by variant (ms)"),
    groups.map((item) => {
      const metric = item.metrics.total_latency_ms;
      return el("div", { class: "chart-row" }, el("span", {}, label(item)),
        metric.mean != null ? el("meter", { min: 0, max: limit, value: metric.mean, "aria-label": label(item) }) : el("span"),
        el("span", {}, number(metric.mean)));
    }));
  return card("Comparison", groups.length ? chart : muted("No comparison groups."),
    table("Measured trial summaries", ["Variant", "Completed / planned", "Quality passed / evaluated",
      "Mean latency (ms)", "Mean tokens/s", "Mean cached tokens"],
    groups.map((item) => [label(item), `${item.succeeded} / ${item.planned_samples}`,
      item.evaluated ? `${item.passed} / ${item.evaluated}` : "Unavailable",
      number(item.metrics.total_latency_ms.mean), number(item.metrics.tokens_per_second.mean),
      number(item.metrics.cached_input_tokens.mean)])),
    table("Individual trials", ["Model", "Variant", "Repeat", "Cache", "Status", "Charged tokens", "Settings"],
      report.trials.map((item) => [item.model, item.variant, item.repeat,
        item.warmup ? "Warmup" : item.cache_mode, badge(item.status), number(item.charged_tokens),
        el("details", {}, el("summary", {}, "Parameters"), el("pre", {}, JSON.stringify(item.parameters, null, 2)))])));
}

export async function experiments(context) {
  const { models } = await api("/models");
  if (!context.active()) return;
  const list = card("Saved plans");
  const detail = el("div", { class: "stack" });
  let selected = null;
  let generation = 0;
  let offset = 0;
  const choices = models.filter((model) => model.provider === "local");
  const modelsInput = el("fieldset", {}, el("legend", {}, "Local models"),
    choices.map((model) => el("label", { class: "check" },
      input("models", "checkbox", { value: model.model_id }), model.model_id)));
  const configField = (title, name, value, min, max) => field(title,
    input(name, "number", { value, min, max, required: true }));
  const create = form(context, "Save plan", async (values) => {
    const models = values.getAll("models");
    const cacheModes = values.getAll("cache");
    if (!models.length || !cacheModes.length) throw new Error("Choose at least one model and one cache condition.");
    let sweep;
    try { sweep = JSON.parse(values.get("sweep") || "{}"); } catch { throw new Error("Enter sweep axes as a JSON object."); }
    if (!sweep || typeof sweep !== "object" || Array.isArray(sweep)) throw new Error("Enter sweep axes as a JSON object.");
    const saved = await api("/experiments", { method: "POST", body: {
      models, sweep, cache_modes: cacheModes, evaluation: values.get("evaluation"),
      json_output: values.has("json"), repeats: Number(values.get("repeats")),
      timeout_seconds: Number(values.get("timeout")), max_total_tokens: Number(values.get("budget")),
      parameters: { seed: Number(values.get("seed")), max_tokens: Number(values.get("max_tokens")) },
    } });
    offset = 0;
    await Promise.all([loadPlans(), open(saved.id)]);
  }, modelsInput,
  el("div", { class: "form-grid" },
    configField("Repeats", "repeats", 1, 1, 4), configField("Seed", "seed", 42, 0, 2147483647),
    configField("Output tokens", "max_tokens", 128, 1, 2048), configField("Token budget", "budget", 8192, 1, 32768),
    configField("Deadline (seconds)", "timeout", 120, 1, 300),
    field("Evaluate output", select("evaluation", [["none", "None"], ["exact", "Exact match"],
      ["contains", "Contains text"], ["json_object", "Valid JSON object"]]))),
  field("Sweep axes (JSON)", el("textarea", { name: "sweep", placeholder: '{"temperature": [0.0, 0.5]}' })),
  el("fieldset", {}, el("legend", {}, "Prompt-cache conditions"),
    ["default", "cold", "warm"].map((value) => el("label", { class: "check" },
      input("cache", "checkbox", { value, checked: value === "default" }), value))),
  el("label", { class: "check" }, input("json", "checkbox"), "Request JSON object output"));
  context.view.append(el("div", { class: "split" },
    card("New experiment", choices.length ? create : muted("Your account has no enabled local models.")), list), detail);

  async function loadPlans() {
    const plans = await api(`/experiments?limit=10&offset=${offset}`);
    if (!context.active()) return;
    list.replaceChildren(el("h2", {}, "Saved plans"),
      table("Experiments", ["Created", "Status", "Trials", "Action"], plans.map((plan) =>
        [date(plan.created_at), badge(plan.status), plan.planned_trials,
          action(context, "Open", () => open(plan.id), { class: "secondary", "aria-label": `Open experiment ${plan.id}` })])),
      pager(context, offset ? () => { offset -= 10; return loadPlans(); } : null,
        plans.length === 10 ? () => { offset += 10; return loadPlans(); } : null));
  }
  async function open(id) {
    const ticket = ++generation;
    selected = id;
    const report = await api(`/experiments/${id}`);
    if (context.active() && ticket === generation) render(report, true);
  }
  function render(report, focus = false) {
    const base = `/experiments/${report.id}`;
    const prompt = el("textarea", { name: "prompt", required: true, maxlength: 10000 });
    const evaluatesText = ["exact", "contains"].includes(report.config.evaluation);
    const expected = input("expected", "text", { required: true, maxlength: 4000 });
    const controls = row(action(context, "Refresh results", () => open(report.id), { class: "secondary" }),
      ["pending", "running"].includes(report.status) ? action(context, "Cancel experiment", async () => {
        await api(`${base}/cancel`, { method: "POST" });
        await Promise.all([loadPlans(), open(report.id)]);
      }, { class: "secondary" }) : null);
    const run = report.status === "pending" ? form(context, "Run experiment", async (values) => {
      const body = { prompt: values.get("prompt"), ...(evaluatesText ? { expected: values.get("expected") } : {}) };
      prompt.value = "";
      expected.value = "";
      context.report("Experiment running. Refresh its results to inspect progress.");
      const result = await api(`${base}/run`, { method: "POST", body });
      if (context.active() && selected === report.id) {
        generation += 1;
        render(result, true);
        context.report(`Experiment ${result.status.replaceAll("_", " ")}.`);
      }
      await loadPlans();
    }, field("Prompt for this run", prompt), evaluatesText ? field("Expected text", expected) : null) : null;
    const results = card("Experiment results", row(badge(report.status), muted(
      `${number(report.charged_tokens)} charged tokens · ${report.planned_trials} planned trials`)), controls, run),
      heading = results.querySelector("h2");
    heading.tabIndex = -1;
    detail.replaceChildren(results, comparison(report));
    if (focus) heading.focus();
  }
  await loadPlans();
}
