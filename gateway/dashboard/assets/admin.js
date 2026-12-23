import { action, api, badge, card, date, el, field, form, input, muted, number, pager, query, row, select, table } from "./ui.js";
import { keyTable } from "./api-keys.js?v=3";

export async function registry(context) {
  const contents = el("div", { class: "stack" });
  const sync = action(context, "Sync llama.cpp models", async () => {
    await api("/admin/models/sync", { method: "POST" });
    await load();
    context.report("Local registry synchronized.");
  });
  context.view.append(card("Registry controls", row(sync)), contents);
  async function load() {
    const models = await api("/admin/models");
    if (!context.active()) return;
    contents.replaceChildren(...models.map((model) => {
      const setting = (title, name, value, min, max) => field(title,
        input(name, "number", { value, min, max, required: true }));
      const editor = form(context, "Save model", async (values) => {
        await api(`/admin/models/${encodeURIComponent(model.provider)}/${encodeURIComponent(model.model_id)}`, {
          method: "PATCH", body: { enabled: values.has("enabled"), context_tokens: Number(values.get("context")),
            max_output_tokens: Number(values.get("output")) },
        });
        context.report(`Saved settings for ${model.model_id}.`);
        await load();
      }, row(
        setting("Context tokens", "context", model.context_tokens, 2, 4096),
        setting("Maximum output tokens", "output", model.max_output_tokens, 1, 2047),
        el("label", { class: "check" }, input("enabled", "checkbox", { checked: model.enabled }), "Enabled"),
      ));
      return card(model.model_id, row(badge(model.provider), badge(model.available ? "Available" : "Unavailable"),
        badge(model.enabled ? "Enabled" : "Disabled")), editor);
    }));
    if (!models.length) contents.append(muted("No registered models."));
  }
  await load();
}

const QUOTAS = [
  ["daily_request_limit", "Daily requests"], ["monthly_request_limit", "Monthly requests"],
  ["daily_token_limit", "Daily tokens"], ["monthly_token_limit", "Monthly tokens"],
  ["requests_per_minute", "Requests per minute"], ["max_concurrent_requests", "Concurrent requests"],
  ["max_output_tokens", "Maximum output tokens"], ["openai_daily_request_limit", "OpenAI daily requests"],
  ["openai_monthly_request_limit", "OpenAI monthly requests"], ["openai_daily_token_limit", "OpenAI daily tokens"],
  ["openai_monthly_token_limit", "OpenAI monthly tokens"],
];

export async function users(context) {
  const filter = select("status", [["", "All statuses"], ["pending", "Pending approval"], ["active", "Active"],
    ["suspended", "Suspended"], ["rejected", "Rejected"]]);
  const accounts = el("div", { class: "stack" });
  const editor = el("div", { class: "stack" });
  const reason = input("reason", "text", { maxlength: 500 });
  context.view.append(
    card("Account controls", row(field("Account status", filter),
      field("Reason for the next account action (optional)", reason),
      action(context, "My model access", () => edit(context.profile, { modelAccessOnly: true })))),
    card("Accounts", accounts), editor,
  );
  let offset = 0;
  let revision = 0;
  filter.addEventListener("change", async () => {
    offset = 0;
    try { await load(); } catch (error) { context.report(error.message, true); }
  });
  async function load() {
    const ticket = ++revision;
    const result = await api(`/admin/users?${query({ account_status: filter.value, limit: 15, offset })}`);
    if (!context.active() || ticket !== revision) return;
    accounts.replaceChildren(table("Accounts", ["Name", "Email", "Role", "Status", "Actions"],
      result.users.map((user) => {
        const options = user.role === "admin" ? [] : ({
          pending: [["Approve", "approve"], ["Reject", "reject"]],
          active: [["Suspend", "suspend"]], suspended: [["Reactivate", "reactivate"]],
        }[user.status] ?? []);
        return [user.full_name, user.email, user.role, badge(user.status), row(
          options.map(([label, verb]) => action(context, label, async () => {
            const result = await api(`/admin/users/${user.user_id}/${verb}`, { method: "POST", body: {
              reason: reason.value.trim() || null,
            } });
            reason.value = "";
            context.report(result.message);
            await load();
          }, { class: "secondary", "aria-label": `${label} ${user.email}` })),
          user.role !== "admin" ? action(context, "Quotas", () => edit(user), {
            class: "secondary", "aria-label": `Quotas for ${user.email}`,
          }) : null,
          user.role !== "admin" ? action(context, "API keys", () => manageKeys(user), {
            class: "secondary", "aria-label": `API keys for ${user.email}`,
          }) : null,
          action(context, "Usage", () => context.showUsage(user), {
            class: "secondary", "aria-label": `Usage for ${user.email}`,
          }),
        )];
      })),
      pager(context, offset ? () => { offset -= 15; return load(); } : null,
        offset + 15 < result.total ? () => { offset += 15; return load(); } : null),
    );
  }
  let editorRevision = 0;
  async function manageKeys(user) {
    const ticket = ++editorRevision;
    const { keys } = await api(`/admin/users/${user.user_id}/api-keys`);
    if (!context.active() || ticket !== editorRevision) return;
    editor.replaceChildren(card(`API keys for ${user.email}`, keyTable(context, keys, async (key) => {
      await api(`/admin/api-keys/${key.id}`, { method: "DELETE" });
      if (ticket === editorRevision) {
        await manageKeys(user);
        context.report(`Revoked ${key.name}.`);
      }
    })));
  }

  async function edit(user, { modelAccessOnly = false } = {}) {
    const ticket = ++editorRevision;
    const route = `/admin/users/${user.user_id}/limits`;
    const [limits, models] = await Promise.all([api(route), api("/admin/models")]);
    if (!context.active() || ticket !== editorRevision) return;
    const externalAccess = input("external", "checkbox", { checked: limits.allow_external_providers });
    const allowlist = (provider, key, title) => {
      const registry = new Map(models.filter((model) => model.provider === provider)
        .map((model) => [model.model_id, model]));
      const options = new Set([...registry.keys(), ...limits[key]]);
      return el("fieldset", {}, el("legend", {}, title), [...options].map((id) => {
        const model = registry.get(id);
        const permission = input(key, "checkbox", { value: id, checked: limits[key].includes(id) });
        const status = el("span", { class: "muted" });
        function updateStatus() {
          if (!model?.available) status.textContent = "Unavailable";
          else if (!model.enabled) status.textContent = "Disabled in registry";
          else if (provider === "openai" && !externalAccess.checked) status.textContent = "External access off";
          else status.textContent = permission.checked ? "Selectable" : "Available · access not granted";
        }
        permission.addEventListener("change", updateStatus);
        if (provider === "openai") externalAccess.addEventListener("change", updateStatus);
        updateStatus();
        return el("label", { class: "check" }, permission, el("span", {}, id, " · ", status));
      }));
    };
    const formTitle = modelAccessOnly ? "My model access" : `Quotas for ${user.email}`;
    const saveLabel = modelAccessOnly ? "Save model access" : "Save quotas";
    const quotaForm = form(context, saveLabel, async (values) => {
      const changes = {};
      if (!modelAccessOnly) {
        for (const [key] of QUOTAS) {
          const value = Number(values.get(key));
          if (value !== limits[key]) changes[key] = value;
        }
        const external = values.has("external");
        if (external !== limits.allow_external_providers) changes.allow_external_providers = external;
      }
      for (const key of ["allowed_models", "openai_allowed_models"]) {
        const valuesForKey = values.getAll(key);
        if (limits[key].length !== valuesForKey.length || valuesForKey.some((value) => !limits[key].includes(value))) {
          changes[key] = valuesForKey;
        }
      }
      if (!Object.keys(changes).length) {
        context.report(modelAccessOnly ? "No model access changes to save." : "No quota changes to save.");
        return;
      }
      const comment = values.get("reason").trim();
      await api(route, { method: "PATCH", body: { ...changes, ...(comment ? { reason: comment } : {}) } });
      context.report(modelAccessOnly ? "Saved your model access." : `Saved quotas for ${user.email}.`);
      if (ticket === editorRevision) await edit(user, { modelAccessOnly });
    }, modelAccessOnly ? null : el("div", { class: "form-grid" }, QUOTAS.map(([name, label]) => field(label, input(name, "number", {
      required: true, min: name === "max_output_tokens" ? 1 : 0,
      max: name === "max_output_tokens" ? 2048 : 2147483647, value: limits[name],
    })))),
    el("div", { class: "split" }, allowlist("local", "allowed_models", "Allowed local models"),
      allowlist("openai", "openai_allowed_models", "Allowed OpenAI models")),
    modelAccessOnly ? null : el("label", { class: "check" }, externalAccess,
      "Allow external providers"), field("Reason (optional)", input("reason", "text", { maxlength: 500 })));
    const heading = el("h2", { tabindex: "-1" }, formTitle);
    editor.replaceChildren(el("section", { class: "card" }, heading, quotaForm));
    heading.focus();
  }
  await load();
}

export function historyCleanup(context) {
  const result = el("div", { class: "stack", "aria-live": "polite" });
  let revision = 0;
  const filters = form(context, "Preview deletion", async (values) => {
    const ticket = ++revision;
    result.replaceChildren();
    const start = new Date(values.get("start"));
    const before = new Date(values.get("before"));
    if (!(start < before)) throw new Error("Choose an end after the start.");
    const body = { start: start.toISOString(), before: before.toISOString() };
    const path = "/admin/usage/history-cleanup";
    const { eligible } = await api(`${path}/preview`, { method: "POST", body });
    if (!context.active() || ticket !== revision) return;
    result.replaceChildren(el("p", {}, `${eligible} eligible requests from ${start.toLocaleString()} to before ${before.toLocaleString()}.`),
      eligible ? form(context, "Permanently delete requests", async () => {
        if (ticket !== revision) return;
        const { deleted } = await api(path, { method: "POST", body });
        if (!context.active() || ticket !== revision) return;
        result.replaceChildren(el("p", {}, `Deleted ${deleted} requests.`));
      }, field("I confirm permanent deletion for this date range", input("confirm", "checkbox", { required: true }))) : null);
  }, row(field("From (local time)", input("start", "datetime-local", { required: true })),
    field("Before (local time)", input("before", "datetime-local", { required: true }))));
  filters.addEventListener("input", () => {
    revision += 1;
    result.replaceChildren();
  });
  context.view.append(card("Delete request history",
    muted("Choose a date and time range across all users. Cleanup preserves current UTC month usage for quotas and skips in-progress work."),
    muted("PostgreSQL can reuse the freed space after vacuuming. Deletion does not immediately shrink database files."),
    filters, result));
}

export async function audit(context) {
  const box = el("div", { class: "stack" });
  let offset = 0;
  const criteria = form(context, "Filter audit", async () => { offset = 0; await load(); },
    field("Target user ID (optional)", input("target", "text", { maxlength: 36 })));
  context.view.append(card("Recent administrative changes", criteria, box));
  async function load() {
    const result = await api(`/admin/audit?${query({ offset, limit: 20,
      target_user_id: new FormData(criteria).get("target") })}`);
    if (!context.active()) return;
    box.replaceChildren(table("Audit entries", ["Time", "Action", "Administrator", "Target", "Details"],
      result.items.map((entry) => [date(entry.created_at), entry.action, entry.admin_id,
        entry.target_user_id ?? [entry.resource_provider, entry.resource_model_id].filter(Boolean).join(" / "),
        el("details", {}, el("summary", {}, "View change"), entry.reason ? el("p", {}, entry.reason) : null,
          el("pre", {}, JSON.stringify({ before: entry.previous_values, after: entry.new_values }, null, 2)))])),
      pager(context, offset ? () => { offset -= 20; return load(); } : null,
        result.next_offset != null ? () => { offset = result.next_offset; return load(); } : null));
  }
  await load();
}
