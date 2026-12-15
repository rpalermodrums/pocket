/* SPDX-License-Identifier: AGPL-3.0-only */
/**
 * Minimal zero-dependency browser SDK for Pocket's local Clasp gateway (pocket.clasp/v1).
 *
 * Usage inside a Clasp-mounted micro-app:
 *   import { ClaspClient } from "/clasp/v1/client.mjs";
 *   const clasp = ClaspClient.fromDocument();
 *   const info = await clasp.info();
 *   const receipt = await clasp.call("identify_audio", { path: "take.wav" });
 */

export class ClaspError extends Error {
  constructor(envelope, status) {
    super(envelope && envelope.message ? envelope.message : `Clasp error (${status})`);
    this.name = "ClaspError";
    this.status = status;
    this.schema = envelope ? envelope.schema : null;
    this.code = envelope ? envelope.code : "invalid_request";
    this.hint = envelope && envelope.hint ? envelope.hint : null;
    this.envelope = envelope || null;
  }
}

export class ClaspClient {
  constructor({ baseUrl = "", csrfToken = null, bearerToken = null, defaultWorkspace = null } = {}) {
    this.baseUrl = baseUrl.replace(/\/+$/, "");
    this.csrfToken = csrfToken;
    this.bearerToken = bearerToken;
    this.defaultWorkspace = defaultWorkspace;
  }

  static fromDocument(doc = document) {
    const meta = doc.querySelector('meta[name="pocket-clasp-csrf"]');
    const csrfToken = meta ? meta.getAttribute("content") : null;
    return new ClaspClient({ csrfToken });
  }

  async _fetchJson(path, options = {}) {
    const response = await fetch(`${this.baseUrl}${path}`, {
      cache: "no-store",
      credentials: "same-origin",
      ...options,
    });
    const text = await response.text();
    let data = null;
    if (text) {
      try {
        data = JSON.parse(text);
      } catch {
        data = { schema: "pocket.error/v3", code: "invalid_request", error: "DecodeError", message: text };
      }
    }
    if (!response.ok) {
      throw new ClaspError(data, response.status);
    }
    return data;
  }

  async info() {
    return this._fetchJson("/clasp/v1/info");
  }

  async capabilities({ domain = null, limit = 50, cursor = null } = {}) {
    const params = new URLSearchParams();
    if (domain) params.set("domain", domain);
    if (limit !== null && limit !== undefined) params.set("limit", String(limit));
    if (cursor) params.set("cursor", cursor);
    const qs = params.toString();
    return this._fetchJson(`/clasp/v1/capabilities${qs ? `?${qs}` : ""}`);
  }

  async providers({ domain = null, readOnly = null } = {}) {
    const params = new URLSearchParams();
    if (domain) params.set("domain", domain);
    if (readOnly !== null && readOnly !== undefined) params.set("read_only", String(Boolean(readOnly)));
    const qs = params.toString();
    return this._fetchJson(`/clasp/v1/providers${qs ? `?${qs}` : ""}`);
  }

  async providerSchema(name) {
    return this._fetchJson(`/clasp/v1/providers/${encodeURIComponent(name)}`);
  }

  async listFiles({ workspace = null, dir = "", kind = null, maxDepth = 2, limit = 200 } = {}) {
    const params = new URLSearchParams();
    const ws = workspace || this.defaultWorkspace;
    if (ws) params.set("workspace", ws);
    if (dir) params.set("dir", dir);
    if (kind) params.set("kind", kind);
    params.set("max_depth", String(maxDepth));
    params.set("limit", String(limit));
    return this._fetchJson(`/clasp/v1/workspace/files?${params.toString()}`);
  }

  mediaUrl(relativePath, workspace = null) {
    const encoded = relativePath
      .replace(/^\/+/, "")
      .split("/")
      .map((part) => encodeURIComponent(part))
      .join("/");
    const ws = workspace || this.defaultWorkspace;
    const qs = ws ? `?workspace=${encodeURIComponent(ws)}` : "";
    return `${this.baseUrl}/clasp/v1/workspace/media/${encoded}${qs}`;
  }

  async audit({ limit = 50 } = {}) {
    return this._fetchJson(`/clasp/v1/audit?limit=${encodeURIComponent(String(limit))}`);
  }

  async call(provider, args = {}, { workspace = null, actorKind = null } = {}) {
    const headers = { "Content-Type": "application/json" };
    if (this.bearerToken) {
      headers.Authorization = `Bearer ${this.bearerToken}`;
    } else if (this.csrfToken) {
      headers["X-Pocket-CSRF"] = this.csrfToken;
    }
    const body = { arguments: args };
    const ws = workspace || this.defaultWorkspace;
    if (ws) body.workspace = ws;
    if (actorKind) body.actor_kind = actorKind;
    const envelope = await this._fetchJson(`/clasp/v1/providers/${encodeURIComponent(provider)}`, {
      method: "POST",
      headers,
      body: JSON.stringify(body),
    });
    return envelope.result;
  }

  newRequestId(prefix = "clasp") {
    const random =
      typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
        ? crypto.randomUUID().replace(/-/g, "").slice(0, 16)
        : Math.random().toString(16).slice(2, 18);
    return `${prefix}-${Date.now().toString(36)}-${random}`;
  }
}
