import { afterEach, describe, expect, it, vi } from "vitest";

import { api, ApiError, qs } from "./api";

afterEach(() => vi.unstubAllGlobals());

function stubFetch(impl: () => Promise<Response>) {
  const f = vi.fn(impl);
  vi.stubGlobal("fetch", f);
  return f;
}

describe("qs", () => {
  it("drops empty values and encodes the rest", () => {
    expect(qs({ as_of: "2026-01-06T18:30:00+00:00", empty: "", none: null, undef: undefined, n: 0 })).toBe(
      "?as_of=2026-01-06T18%3A30%3A00%2B00%3A00&n=0",
    );
    expect(qs({})).toBe("");
  });
});

describe("api", () => {
  it("prefixes /api, sends JSON and parses JSON responses", async () => {
    const f = stubFetch(async () => new Response(JSON.stringify({ ok: 1 }), { headers: { "content-type": "application/json" } }));
    await expect(api("/v1/x", { method: "POST", json: { a: 1 } })).resolves.toEqual({ ok: 1 });
    const [url, init] = f.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/v1/x");
    expect(init.body).toBe('{"a":1}');
    expect((init.headers as Record<string, string>)["content-type"]).toBe("application/json");
    expect(init.credentials).toBe("same-origin");
  });

  it("surfaces the API error envelope with code, details and request id", async () => {
    stubFetch(
      async () =>
        new Response(JSON.stringify({ error: { code: "stale_revision", message: "Deployment changed", details: { live: 3 } } }), {
          status: 409,
          headers: { "content-type": "application/json", "x-request-id": "req-1" },
        }),
    );
    const err = (await api("/v1/x").catch((e) => e)) as ApiError;
    expect(err).toBeInstanceOf(ApiError);
    expect([err.status, err.code, err.message, err.requestId]).toEqual([409, "stale_revision", "Deployment changed", "req-1"]);
    expect(err.details).toEqual({ live: 3 });
  });

  it("treats a network failure and a non-JSON 5xx (proxy without API) as disconnected", async () => {
    stubFetch(async () => {
      throw new TypeError("fetch failed");
    });
    expect(((await api("/v1/x").catch((e) => e)) as ApiError).code).toBe("disconnected");
    stubFetch(async () => new Response("Bad Gateway", { status: 502, statusText: "Bad Gateway" }));
    const err = (await api("/v1/x").catch((e) => e)) as ApiError;
    expect([err.status, err.code]).toEqual([502, "disconnected"]);
  });

  it("keeps a non-JSON 4xx as an http error", async () => {
    stubFetch(async () => new Response("nope", { status: 404, statusText: "Not Found" }));
    const err = (await api("/v1/x").catch((e) => e)) as ApiError;
    expect([err.status, err.code]).toEqual([404, "http_error"]);
  });
});
