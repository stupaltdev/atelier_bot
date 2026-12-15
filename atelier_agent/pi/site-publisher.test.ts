import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import {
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
