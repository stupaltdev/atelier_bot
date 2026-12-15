import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import {
  isPublishConfigured,
  listWebsites,
  publishWebsites,
  readWebsiteFile,
  updateSiteFile,
  validateRelativePath,
  validateSiteName,
  writeSiteFiles,
} from "./site-publisher.ts";

function tempdir(): string {
  return mkdtempSync(join(tmpdir(), "atelier-sites-test-"));
}

test("validates site names and paths", () => {
  assert.equal(validateSiteName("My Cool Site"), "my-cool-site");
  assert.equal(validateRelativePath("assets/app.js"), "assets/app.js");
  assert.throws(() => validateRelativePath("../secret"), /invalid file path/);
  assert.throws(() => validateRelativePath("assets/../secret"), /invalid file path/);
});

test("writes, reads, updates, and lists a website", async () => {
  const dir = tempdir();
  try {
    const created = await writeSiteFiles(dir, "Demo", [
      { path: "index.html", content: "<h1>demo</h1>" },
      { path: "assets/app.js", content: "console.log('demo')" },
    ]);
    assert.deepEqual(created, { name: "demo", files: 2, bytes: 32 });
    assert.equal(await readWebsiteFile(dir, "demo", "index.html"), "<h1>demo</h1>");
    assert.deepEqual(await listWebsites(dir), [{ name: "demo", files: 2 }]);
    await updateSiteFile(dir, "demo", { path: "style.css", content: "body{}" });
    assert.equal(readFileSync(join(dir, "demo", "style.css"), "utf8"), "body{}");
    await assert.rejects(
      writeSiteFiles(dir, "demo", [{ path: "index.html", content: "replacement" }]),
      /already exists/,
    );
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("publishes all websites through the Pages direct-upload flow", async () => {
  const dir = tempdir();
  const originalFetch = globalThis.fetch;
  const calls: { url: string; method: string; body: unknown }[] = [];
  const projects = "/client/v4/accounts/account/pages/projects";
  const project = `${projects}/test-project`;
  const methods = new Map([
    [projects, "POST"],
    [project, "GET"],
    [`${project}/upload-token`, "GET"],
    ["/client/v4/pages/assets/check-missing", "POST"],
    ["/client/v4/pages/assets/upload", "POST"],
    ["/client/v4/pages/assets/upsert-hashes", "POST"],
    [`${project}/deployments`, "POST"],
    [`${project}/domains`, "POST"],
    [`${project}/domains/sites.example.com`, "GET"],
  ]);
  try {
    await writeSiteFiles(dir, "demo", [
      { path: "index.html", content: "<h1>demo</h1>" },
      { path: "style.css", content: "body{}" },
    ]);
    (globalThis as unknown as { fetch: unknown }).fetch = async (url: string | URL, init: RequestInit = {}) => {
      const target = String(url);
      const path = new URL(target).pathname;
      const method = init.method ?? "GET";
      calls.push({ url: target, method, body: init.body });
      const expected = methods.get(path);
      if (!expected) return new Response(null, { status: 404, statusText: "Not Found" });
      if (method !== expected) return new Response(null, {
        status: 405,
        statusText: "Method Not Allowed",
        headers: { Allow: expected },
      });
      if (method === "GET") assert.equal(init.body, undefined);
      if (path === project || path === `${project}/domains/sites.example.com`) {
        return new Response(null, { status: 404, statusText: "Not Found" });
      }
      let result: unknown = {};
      if (path === projects) result = { subdomain: "test-project.pages.dev" };
      if (target.endsWith("/upload-token")) result = { jwt: "jwt" };
      if (target.endsWith("/check-missing")) result = JSON.parse(String(init.body)).hashes;
      if (target.endsWith("/deployments")) result = { url: "https://deployment.pages.dev" };
      if (target.includes("/domains")) result = { status: "pending" };
      return Response.json({ success: true, result });
    };

    const result = await publishWebsites(
      dir,
      { accountId: "account", apiToken: "token", projectName: "test-project", customDomain: "sites.example.com" },
      "demo",
    );

    assert.equal(result.url, "https://sites.example.com/demo/");
    assert.equal(result.files, 3);
    assert.equal(result.customDomainStatus, "pending");
    assert.deepEqual(new Set(calls.map((call) => new URL(call.url).pathname)), new Set(methods.keys()));
    const paths = calls.map((call) => `${call.method} ${call.url}`);
    assert.ok(paths.some((path) => path.endsWith("/upload-token")));
    assert.ok(paths.some((path) => path.endsWith("/pages/assets/check-missing")));
    assert.ok(paths.some((path) => path.endsWith("/pages/assets/upload")));
    assert.ok(paths.some((path) => path.endsWith("/pages/assets/upsert-hashes")));
    const deployment = calls.find((call) => call.url.endsWith("/deployments"));
    assert.ok(deployment?.body instanceof FormData);
    const manifest = JSON.parse((deployment.body as FormData).get("manifest") as string);
    assert.deepEqual(Object.keys(manifest).sort(), ["/demo/index.html", "/demo/style.css", "/index.html"]);
  } finally {
    (globalThis as unknown as { fetch: unknown }).fetch = originalFetch;
    rmSync(dir, { recursive: true, force: true });
  }
});

test("detects whether Cloudflare Pages publishing is configured", () => {
  assert.equal(isPublishConfigured({ accountId: "a", apiToken: "t", projectName: "p" }), true);
  assert.equal(isPublishConfigured({ accountId: "", apiToken: "t", projectName: "p" }), false);
  assert.equal(isPublishConfigured({ accountId: "a", apiToken: "", projectName: "p" }), false);
  assert.equal(isPublishConfigured({ accountId: "a", apiToken: "t", projectName: "" }), false);
});

test("serializes concurrent publishes via lockfile and recovers stale locks", async () => {
  const dir = tempdir();
  const originalFetch = globalThis.fetch;
  let inFlight = 0;
  let maxConcurrent = 0;
  const order: string[] = [];

  (globalThis as unknown as { fetch: typeof fetch }).fetch = (async (input: string | URL, init?: RequestInit) => {
    const url = String(input);
    const json = (result: unknown) =>
      new Response(JSON.stringify({ success: true, result }), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
    if (url.endsWith("/pages/projects/atelier-nib-sites")) {
      inFlight += 1;
      maxConcurrent = Math.max(maxConcurrent, inFlight);
      order.push("start");
      await new Promise((r) => setTimeout(r, 40));
      return json({ subdomain: "atelier-nib-sites.pages.dev" });
    }
    if (url.endsWith("/upload-token")) return json({ jwt: "test-jwt" });
    if (url.endsWith("/check-missing")) return json([]);
    if (url.endsWith("/upsert-hashes")) return json(null);
    if (url.endsWith("/deployments") && init?.method === "POST") {
      order.push("end");
      inFlight -= 1;
      return json({ url: "https://deploy.atelier-nib-sites.pages.dev" });
    }
    throw new Error(`unexpected fetch: ${url}`);
  }) as typeof fetch;

  try {
    await writeSiteFiles(dir, "alpha", [{ path: "index.html", content: "<h1>alpha</h1>" }]);
    // Plant a stale lock from a dead PID so recovery is also verified.
    writeFileSync(join(dir, ".publish.lock"), JSON.stringify({ pid: 999999, startedAt: 0 }));

    const cfg = { accountId: "acc", apiToken: "tok", projectName: "atelier-nib-sites" };
    await Promise.all([publishWebsites(dir, cfg, "alpha"), publishWebsites(dir, cfg, "alpha")]);

    assert.equal(maxConcurrent, 1);
    assert.deepEqual(order, ["start", "end", "start", "end"]);
  } finally {
    (globalThis as unknown as { fetch: unknown }).fetch = originalFetch;
    rmSync(dir, { recursive: true, force: true });
  }
});
