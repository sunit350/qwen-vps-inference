import { action, api, card, date, el, field, form, input, muted, number, row, table } from "./ui.js";
import { infer, usage } from "./workbench.js?v=5";
import { experiments } from "./experiments.js";
import { apiKeys } from "./api-keys.js?v=3";
import { audit, historyCleanup, registry, users } from "./admin.js?v=4";

const view = document.querySelector("#view");
const navigation = document.querySelector("#navigation");
const account = document.querySelector("#account");
const title = document.querySelector("#page-title");
const pageContext = document.querySelector("#page-context");
const notice = document.querySelector("#notice");
const pages = {
  usage: ["Usage", "Review inference activity, token accounting, and current limits.", usage],
  inference: ["Chat", "Continue a conversation with a model available to your account.", infer],
  experiments: ["Experiments", "Compare models and settings across repeat trials.", experiments],
  "api-keys": ["API keys", "Create and revoke keys for hosted model requests.", apiKeys],
  security: ["Account security", "Change your password or end all active sessions.", security],
  models: ["Model registry", "Set model availability and token limits.", registry, true],
  users: ["Users and quotas", "Review approvals and manage access and workload limits.", users, true],
  "system-resources": ["System resources", "View VPS memory and application filesystem usage.", systemResources, true],
  "history-cleanup": ["History cleanup", "Preview and delete old inference request records.", historyCleanup, true],
  audit: ["Audit log", "Review changes made by administrators.", audit, true],
};
let profile = null;
let revision = 0;
let userScope = null;

async function systemResources(context) {
  const contents = el("div", { class: "cards", "aria-live": "polite" });
  const modelContents = el("div", { class: "stack", "aria-live": "polite" });
  const gib = (value) => `${(value / 1024 ** 3).toLocaleString(undefined, { maximumFractionDigits: 2 })} GiB`;
  async function refresh() {
    const [resources, models] = await Promise.all([
      api("/admin/system/resources"),
      api("/admin/system/models"),
    ]);
    if (!context.active()) return;
    contents.replaceChildren(...[
      ["VPS memory", resources.memory],
      ["Application filesystem", resources.disk],
    ].map(([label, value]) => {
      if (!value) return card(label, muted("Host metrics unavailable."));
      const percent = Math.round(100 * value.used_bytes / value.total_bytes);
      return card(label, el("p", { class: "value" }, `${percent}% used`),
        el("meter", { min: 0, max: 100, value: percent, "aria-label": `${label} used` }),
        muted(`${gib(value.used_bytes)} used · ${gib(value.available_bytes)} available · ${gib(value.total_bytes)} total`));
    }));
    modelContents.replaceChildren(
      muted(`Sampled ${date(models.sampled_at)}`),
      table("Current model activity", ["Provider", "Model", "Users with running requests", "Status", "Allocated host RAM"],
        models.items.map((item) => [
          item.provider, item.model, number(item.active_users, 0), item.status,
          item.allocated_host_bytes == null ? "—" : gib(item.allocated_host_bytes),
        ])));
  }
  context.view.append(row(action(context, "Refresh", refresh, { class: "secondary" })), contents,
    card("Live model activity", muted("RAM is the allocation reported by llama.cpp for loaded models, including weights, context, and compute buffers."), modelContents));
  await refresh();
}

function security(context) {
  const currentPassword = input("current_password", "password", { required: true, autocomplete: "current-password" });
  const newPassword = input("new_password", "password", { required: true, minlength: 12, maxlength: 128,
    autocomplete: "new-password" });
  const change = form(context, "Change password", async (values) => {
    currentPassword.value = "";
    newPassword.value = "";
    const result = await api("/auth/change-password", { method: "POST", body: Object.fromEntries(values) });
    context.report(result.message);
  }, field("Current password", currentPassword), field("New password", newPassword));
  const signOutAll = action(context, "Sign out all sessions", async () => {
    await api("/auth/logout-all", { method: "POST" });
    if (!context.active()) return;
    profile = null;
    signIn();
    report("All sessions signed out.");
  }, { class: "secondary" });
  context.view.append(card("Password", change), card("Sessions", row(signOutAll)));
}

function report(message = "", error = false) {
  notice.textContent = message;
  notice.classList.toggle("error", error);
}

function current(ticket) {
  return {
    profile, view, userScope,
    active: () => ticket === revision,
    report: (message, error) => { if (ticket === revision) report(message, error); },
    showUsage: (user) => {
      userScope = { id: user.user_id, email: user.email };
      location.hash = "usage";
    },
  };
}

async function show() {
  if (!profile || location.hash === "#content") return;
  const hash = location.hash.slice(1);
  const name = Object.hasOwn(pages, hash) ? hash : "usage";
  const [heading, description, render, admin] = pages[name];
  if ((admin && profile.role !== "admin") || (profile.is_demo && ["security", "api-keys"].includes(name))) {
    location.hash = "usage";
    return;
  }
  const context = current(++revision);
  if (name === "usage") userScope = null;
  navigation.hidden = false;
  navigation.replaceChildren();
  for (const [key, [label, , , restricted]] of Object.entries(pages)) {
    if (restricted && profile.role !== "admin") continue;
    if (profile.is_demo && ["security", "api-keys"].includes(key)) continue;
    if (key === "models") navigation.append(el("p", { class: "nav-label" }, "Administration"));
    navigation.append(el("a", { href: `#${key}`, "aria-current": key === name ? "page" : null }, label));
  }
  account.replaceChildren(el("p", {}, profile.email), action(context, "Sign out", async () => {
    await api("/auth/logout", { method: "POST" });
    profile = null;
    userScope = null;
    signIn();
  }, { class: "secondary" }));
  document.title = `${heading} · Inference Workbench`;
  title.textContent = heading;
  pageContext.textContent = description;
  report();
  view.replaceChildren();
  try {
    await render(context);
  } catch (error) {
    if (!context.active()) return;
    if (error.status === 401) {
      profile = null;
      signIn();
      report("Your session expired. Sign in again.", true);
    } else {
      report(error.message || "Unable to load this page.", true);
    }
  }
}

function signIn(register = false) {
  const context = current(++revision);
  navigation.hidden = true;
  navigation.replaceChildren();
  account.replaceChildren();
  document.title = "Inference Workbench";
  title.textContent = register ? "Request access" : "Sign in";
  pageContext.textContent = "Inference Workbench";
  report();
  const label = register ? "Request access" : "Sign in";
  const password = input("password", "password", {
    required: true, autocomplete: register ? "new-password" : "current-password",
    minlength: register ? 12 : 1, maxlength: 128,
  });
  const authForm = form(context, label, async (values) => {
    const body = Object.fromEntries(values);
    password.value = "";
    if (register) {
      await api("/auth/register", { method: "POST", body });
      if (context.active()) {
        signIn();
        report("Access requested. An administrator must approve your account.");
      }
    } else {
      const session = await api("/auth/login", { method: "POST", body });
      if (context.active()) {
        profile = session.user;
        await show();
      }
    }
  }, register ? field("Full name", input("full_name", "text", { required: true, autocomplete: "name", maxlength: 150 })) : null,
  field("Email", input("email", "email", { required: true, autocomplete: "username" })),
  field("Password", password));
  const demo = row();
  view.replaceChildren(el("div", { class: "auth" }, card(
    register ? "Create an account" : "Account access", authForm,
    register ? null : demo,
    row(action(context, register ? "Back to sign in" : "Request an account", () => signIn(!register), { class: "secondary" })),
  )));
  if (!register) {
    void api("/auth/demo").then(({ available }) => {
      if (!available || !context.active()) return;
      demo.append(action(context, "Try demo", async () => {
        const session = await api("/auth/demo", { method: "POST", body: {} });
        if (!context.active()) return;
        profile = session.user;
        history.replaceState(null, "", "#inference");
        await show();
      }, { class: "secondary" }));
    }).catch(() => { /* Keep regular sign-in available if the demo check fails. */ });
  }
}

window.addEventListener("hashchange", () => { if (profile) void show(); });
try {
  profile = await api("/auth/me");
  await show();
} catch (error) {
  signIn();
  if (error.status !== 401) report(error.message || "Unable to check your session.", true);
}
