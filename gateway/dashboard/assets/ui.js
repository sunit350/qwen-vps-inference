export function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(attrs)) {
    if (value !== null && value !== undefined && value !== false) {
      node.setAttribute(name, value === true ? "" : String(value));
    }
  }
  for (const child of children.flat(Infinity)) {
    if (child !== null && child !== undefined) node.append(child);
  }
  return node;
}

export class RequestError extends Error {
  constructor(status, detail) {
    super(typeof detail === "string" ? detail : `Request failed (${status}). Check the submitted fields.`);
    this.status = status;
  }
}

export async function api(path, { method = "GET", body, headers = {} } = {}) {
  const response = await fetch(path, {
    method, cache: "no-store", credentials: "same-origin", redirect: "error",
    headers: body === undefined ? headers : { ...headers, "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await response.json().catch(() => null);
  if (!response.ok) throw new RequestError(response.status, data?.detail);
  return data;
}

export const input = (name, type = "text", attrs = {}) => el("input", { name, type, ...attrs });
export const field = (label, control) => el("label", {}, label, control);
export const select = (name, entries) => el("select", { name },
  entries.map(([value, label]) => el("option", { value }, label)));
export const button = (label, attrs = {}) => el("button", { type: "button", ...attrs }, label);
export const row = (...items) => el("div", { class: "row" }, items);
export const card = (title, ...items) => el("section", { class: "card" }, el("h2", {}, title), items);
export const muted = (text) => el("p", { class: "muted" }, text);
export const badge = (text) => el("span", { class: "badge" }, text);
export const date = (value) => value ? new Date(value).toLocaleString() : "Unavailable";
export const number = (value, decimals = 2) => value == null ? "Unavailable"
  : Number(value).toLocaleString(undefined, { maximumFractionDigits: decimals });
export const query = (params) => new URLSearchParams(Object.entries(params).filter(([, value]) =>
  value != null && value !== "")).toString();

export function table(title, headers, rows, empty = "No records.") {
  if (!rows.length) return muted(empty);
  return el("div", { class: "table-wrap", tabindex: "0", "aria-label": title, role: "region" },
    el("table", {}, el("caption", {}, title),
      el("thead", {}, el("tr", {}, headers.map((header) => el("th", { scope: "col" }, header)))),
      el("tbody", {}, rows.map((cells) => el("tr", {}, cells.map((cell) => el("td", {}, cell)))))));
}

export function handle(context, control, callback) {
  return async (event) => {
    event.preventDefault();
    if (control.disabled || !context.active()) return;
    control.disabled = true;
    try {
      await callback();
    } catch (error) {
      context.report(error.message || "Request failed.", true);
    } finally {
      control.disabled = false;
    }
  };
}

export function form(context, submitText, callback, ...contents) {
  const submit = button(submitText, { type: "submit" });
  const formNode = el("form", { class: "stack" }, contents, row(submit));
  formNode.addEventListener("submit", handle(context, submit,
    () => callback(new FormData(formNode), formNode)));
  return formNode;
}

export function action(context, text, callback, attrs = {}) {
  const control = button(text, attrs);
  control.addEventListener("click", handle(context, control, callback));
  return control;
}

export function pager(context, back, next) {
  return row(action(context, "Previous", back ?? (() => {}), { class: "secondary", disabled: !back }),
    action(context, "Next", next ?? (() => {}), { class: "secondary", disabled: !next }));
}
