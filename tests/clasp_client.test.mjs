/* SPDX-License-Identifier: AGPL-3.0-only */
import assert from "node:assert/strict";
import test from "node:test";
import { ClaspClient, ClaspError } from "../src/pocket_music/web/clasp/client.mjs";

test("ClaspClient builds media URLs and unique request IDs", () => {
  const client = new ClaspClient({ csrfToken: "tok-123", defaultWorkspace: "studio" });
  assert.equal(
    client.mediaUrl("sub folder/take #1.wav"),
    "/clasp/v1/workspace/media/sub%20folder/take%20%231.wav?workspace=studio",
  );
  const a = client.newRequestId("harmony");
  const b = client.newRequestId("harmony");
  assert.ok(a.startsWith("harmony-"));
  assert.notEqual(a, b);
});

test("ClaspClient sends CSRF header and surfaces pocket.error/v3 ClaspError", async () => {
  const calls = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    calls.push({ url, init });
    if (url.endsWith("/identify_audio")) {
      return new Response(
        JSON.stringify({ schema: "pocket.clasp-result/v1", ok: true, result: { sample_rate: 48000 } }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }
    return new Response(
      JSON.stringify({
        schema: "pocket.error/v3",
        code: "invalid_arguments",
        error: "PocketError",
        message: "Bad argument",
        hint: "Fix the argument.",
      }),
      { status: 400, headers: { "Content-Type": "application/json" } },
    );
  };
  try {
    const client = new ClaspClient({ csrfToken: "secret-csrf" });
    const res = await client.call("identify_audio", { path: "a.wav" });
    assert.equal(res.sample_rate, 48000);
    assert.equal(calls[0].init.headers["X-Pocket-CSRF"], "secret-csrf");

    await assert.rejects(
      () => client.call("aural_inspect", { path: "missing.aural" }),
      (err) => {
        assert.ok(err instanceof ClaspError);
        assert.equal(err.status, 400);
        assert.equal(err.code, "invalid_arguments");
        assert.equal(err.hint, "Fix the argument.");
        return true;
      },
    );
  } finally {
    globalThis.fetch = origFetch;
  }
});
