/* SPDX-License-Identifier: AGPL-3.0-only */
import { ClaspClient } from "/clasp/v1/client.mjs";

const clasp = ClaspClient.fromDocument();

function pill(text, warn = false) {
  const span = document.createElement("span");
  span.className = warn ? "clasp-pill clasp-pill-warn" : "clasp-pill";
  span.textContent = text;
  return span;
}

async function render() {
  const statusEl = document.getElementById("status-pills");
  const appsEl = document.getElementById("apps-list");
  const appsCountEl = document.getElementById("apps-count");
  const wsEl = document.getElementById("workspaces-list");
  const providerCountEl = document.getElementById("provider-count");
  const errorEl = document.getElementById("error-banner");

  try {
    const info = await clasp.info();
    statusEl.replaceChildren(
      pill(`Pocket ${info.package_version}`),
      pill(info.read_only ? "Read-only" : "Read & write", info.read_only),
      pill(`${info.provider_count} providers`),
    );
    providerCountEl.textContent = `${info.workspaces.length} authorized root${info.workspaces.length === 1 ? "" : "s"}`;

    wsEl.replaceChildren(
      ...info.workspaces.map((ws) => {
        const li = document.createElement("li");
        const left = document.createElement("span");
        const alias = document.createElement("code");
        alias.textContent = ws.alias;
        left.append(alias, ` · ${ws.label}`);
        li.append(left, pill(ws.read_only ? "read-only" : "writable", ws.read_only));
        return li;
      }),
    );

    appsCountEl.textContent = `${info.apps.length} mounted`;
    if (info.apps.length === 0) {
      const empty = document.createElement("div");
      empty.className = "clasp-empty";
      empty.textContent =
        "No micro-apps are mounted yet. Pass --apps-dir <folder> or --app-dir <id>=<folder> when starting pocket clasp, or connect a local client to /clasp/v1/.";
      appsEl.replaceChildren(empty);
    } else {
      appsEl.replaceChildren(
        ...info.apps.map((app) => {
          const link = document.createElement("a");
          link.className = "clasp-app-card";
          link.href = app.url;
          const head = document.createElement("div");
          head.className = "clasp-section-head";
          const title = document.createElement("h3");
          title.textContent = app.title;
          head.append(title, pill(app.badge || (app.builtin ? "Official" : "Community")));
          const desc = document.createElement("p");
          desc.textContent = app.description;
          link.append(head, desc);
          return link;
        }),
      );
    }
  } catch (err) {
    errorEl.hidden = false;
    errorEl.textContent = err.hint ? `${err.message} — ${err.hint}` : err.message;
  }
}

render();
