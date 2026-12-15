import { existsSync } from "node:fs";
import { mkdir, open, readdir, readFile, realpath, rm, stat, unlink, writeFile } from "node:fs/promises";
import { dirname, extname, join, relative, resolve, sep } from "node:path";
import { blake3 } from "@noble/hashes/blake3.js";

export const SITE_NAME_RE = /^[a-z0-9][a-z0-9-]{0,38}$/;
export const MAX_SITE_FILES = 200;
export const MAX_FILE_BYTES = 5 * 1024 * 1024;
export const MAX_TOTAL_BYTES = 50 * 1024 * 1024;
const PUBLISH_LOCK_FILE = ".publish.lock";
const PUBLISH_LOCK_STALE_MS = 120_000;
const PUBLISH_LOCK_WAIT_MS = 90_000;
const PUBLISH_LOCK_POLL_MS = 50;

export interface SiteFileInput {
  path: string;
  content: string;
  encoding?: "utf8" | "base64";
}

export interface PublishConfig {
  accountId: string;
  apiToken: string;
  projectName: string;
  customDomain?: string;
}

export interface PublishResult {
  files: number;
  sites: string[];
  url: string;
  deploymentUrl?: string;
  customDomainStatus?: string;
}

const MIME_TYPES: Record<string, string> = {
  ".aac": "audio/aac",
  ".avif": "image/avif",
  ".css": "text/css",
  ".csv": "text/csv",
  ".gif": "image/gif",
  ".htm": "text/html",
  ".html": "text/html",
  ".ico": "image/x-icon",
  ".jpeg": "image/jpeg",
  ".jpg": "image/jpeg",
  ".js": "text/javascript",
  ".json": "application/json",
  ".map": "application/json",
  ".mjs": "text/javascript",
  ".mp3": "audio/mpeg",
  ".mp4": "video/mp4",
  ".ogg": "audio/ogg",
  ".otf": "font/otf",
  ".png": "image/png",
  ".svg": "image/svg+xml",
  ".txt": "text/plain",
  ".wasm": "application/wasm",
  ".webm": "video/webm",
  ".webp": "image/webp",
  ".woff": "font/woff",
  ".woff2": "font/woff2",
  ".xml": "application/xml",
};


export function validateSiteName(name: string): string {
  const normalized = name.trim().toLowerCase().replace(/[^a-z0-9-]+/g, "-").replace(/^-+|-+$/g, "");
  if (!SITE_NAME_RE.test(normalized)) {
    throw new Error(`invalid site name ${name}: use lowercase letters, numbers, and hyphens`);
  }
  return normalized;
}

export function validateRelativePath(path: string): string {
  const cleaned = path.trim().replace(/\\/g, "/").replace(/^\/+/, "");
  const parts = cleaned.split("/");
  if (
    !cleaned ||
    cleaned.length > 240 ||
    parts.some((part) => !part || part === "." || part === ".." || /[\x00-\x1f<>:"|?*]/.test(part))
  ) {
    throw new Error(`invalid file path: ${path}`);
  }
  return parts.join("/");
}

function decodeContent(file: SiteFileInput): Buffer {
  if ((file.encoding ?? "utf8") === "base64") {
    if (!/^[A-Za-z0-9+/=\r\n]+$/.test(file.content)) throw new Error(`${file.path}: invalid base64 content`);
    return Buffer.from(file.content, "base64");
  }
  return Buffer.from(file.content, "utf8");
}

export async function writeSiteFiles(
  workspaceRoot: string,
  rawName: string,
  files: SiteFileInput[],
  overwrite = false,
): Promise<{ name: string; files: number; bytes: number }> {
  const name = validateSiteName(rawName);
  if (!files.length) throw new Error("pass at least one file");
  if (files.length > MAX_SITE_FILES) throw new Error(`too many files: max ${MAX_SITE_FILES}`);
  const normalized = files.map((file) => ({ ...file, path: validateRelativePath(file.path) }));
  const paths = new Set(normalized.map((file) => file.path.toLowerCase()));
  if (paths.size !== normalized.length) throw new Error("duplicate file paths");
  if (!paths.has("index.html")) throw new Error("index.html is required");
  const encoded = normalized.map((file) => ({ file, data: decodeContent(file) }));
  const total = encoded.reduce((sum, item) => sum + item.data.byteLength, 0);
  const oversized = encoded.find((item) => item.data.byteLength > MAX_FILE_BYTES);
  if (oversized) throw new Error(`${oversized.file.path} is over ${MAX_FILE_BYTES} bytes`);
  if (total > MAX_TOTAL_BYTES) throw new Error(`site is over ${MAX_TOTAL_BYTES} bytes`);

  const root = resolve(workspaceRoot);
  const dir = resolve(root, name);
  if (!dir.startsWith(root + sep)) throw new Error("invalid workspace path");
  if (existsSync(dir) && !overwrite) throw new Error(`${name} already exists; pass overwrite:true to replace it`);
  if (overwrite) await rm(dir, { recursive: true, force: true });
  await mkdir(dir, { recursive: true, mode: 0o700 });
  for (const item of encoded) {
    const target = resolve(dir, item.file.path);
    if (!target.startsWith(dir + sep)) throw new Error(`invalid file path: ${item.file.path}`);
    await mkdir(dirname(target), { recursive: true, mode: 0o700 });
    await writeFile(target, item.data, { mode: 0o600 });
  }
  return { name, files: encoded.length, bytes: total };
}

export async function updateSiteFile(workspaceRoot: string, rawName: string, file: SiteFileInput): Promise<string> {
  const name = validateSiteName(rawName);
  const root = resolve(workspaceRoot);
  const dir = resolve(root, name);
  if (!existsSync(dir)) throw new Error(`no site named ${name}`);
  const rel = validateRelativePath(file.path);
  const data = decodeContent({ ...file, path: rel });
  if (data.byteLength > MAX_FILE_BYTES) throw new Error(`${rel} is over ${MAX_FILE_BYTES} bytes`);
  const target = resolve(dir, rel);
  if (!target.startsWith(dir + sep)) throw new Error(`invalid file path: ${rel}`);
  await mkdir(dirname(target), { recursive: true, mode: 0o700 });
  await writeFile(target, data, { mode: 0o600 });
  return rel;
}

export async function listWebsites(workspaceRoot: string): Promise<{ name: string; files: number }[]> {
  const root = resolve(workspaceRoot);
  if (!existsSync(root)) return [];
  const out = [];
  for (const entry of await readdir(root, { withFileTypes: true })) {
    if (!entry.isDirectory() || !SITE_NAME_RE.test(entry.name)) continue;
    const files = await collectFiles(join(root, entry.name));
    out.push({ name: entry.name, files: files.length });
  }
  return out.sort((a, b) => a.name.localeCompare(b.name));
}

async function resolveWebsiteFile(workspaceRoot: string, rawName: string, rawPath: string): Promise<string> {
  const name = validateSiteName(rawName);
  const rel = validateRelativePath(rawPath);
  const root = await realpath(workspaceRoot).catch(() => undefined);
  if (!root) throw new Error(`no file ${rel} in ${name}`);
  const dir = join(root, name);
  const target = await realpath(join(dir, rel)).catch(() => undefined);
  if (!target?.startsWith(dir + sep)) throw new Error(`no file ${rel} in ${name}`);
  return target;
}

export async function readWebsiteFile(workspaceRoot: string, rawName: string, rawPath: string): Promise<string> {
  return readFile(await resolveWebsiteFile(workspaceRoot, rawName, rawPath), "utf8");
}

export async function readWebsiteFileBytes(
  workspaceRoot: string, rawName: string, rawPath: string, maxBytes: number,
): Promise<Buffer> {
  const target = await resolveWebsiteFile(workspaceRoot, rawName, rawPath);
  const file = await open(target);
  try {
    const stats = await file.stat();
    if (!stats.isFile()) throw new Error("website path is not a file");
    if (stats.size > maxBytes) throw new Error(`website file exceeds the ${maxBytes} byte limit`);
    return await file.readFile();
  } finally {
    await file.close();
  }
}

async function collectFiles(dir: string, base = dir): Promise<{ abs: string; rel: string }[]> {
  const entries = await readdir(dir, { withFileTypes: true });
  const nested = await Promise.all(
    entries.map(async (entry) => {
      if (entry.name.startsWith(".") || entry.name === "node_modules") return [];
      const abs = join(dir, entry.name);
      if (entry.isDirectory()) return collectFiles(abs, base);
      if (!entry.isFile()) return [];
      const rel = relative(base, abs).split(sep).join("/");
      return [{ abs, rel }];
    }),
  );
  return nested.flat();
}

function assetHash(data: Buffer, extension: string): string {
  // Cloudflare Pages hashes the base64 asset contents plus the extension (no dot), then truncates to 32 hex chars.
  const digest = blake3.create({}).update(data.toString("base64")).update(extension).digest();
  return Buffer.from(digest).toString("hex").slice(0, 32);
}

function contentType(path: string): string {
  return MIME_TYPES[extname(path).toLowerCase()] ?? "application/octet-stream";
}

function escapeHtml(text: string): string {
  return text.replace(/[&<>"]/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[ch] ?? ch);
}

function rootIndex(sites: string[]): Buffer {
  const links = sites.map((site) => `<li><a href="/${site}/">${escapeHtml(site)}</a></li>`).join("\n");
  return Buffer.from(
    `<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Atelier sites</title><style>body{font-family:system-ui;margin:4rem auto;max-width:42rem;padding:0 1rem}a{color:inherit}</style></head><body><h1>Atelier sites</h1><ul>${links}</ul></body></html>`,
    "utf8",
  );
}

function errorText(data: unknown, fallback: string): string {
  const errors = (data as { errors?: { message?: string }[] } | null)?.errors;
  const message = errors?.map((item) => item.message).filter(Boolean).join("; ");
  return message || fallback;
}

async function cfFetch<T>(
  config: PublishConfig,
  path: string,
  init: RequestInit = {},
  allow404 = false,
): Promise<T | null> {
  const response = await fetch(`https://api.cloudflare.com/client/v4${path}`, {
    ...init,
    headers: {
      authorization: `Bearer ${config.apiToken}`,
      ...(init.body instanceof FormData ? {} : { "content-type": "application/json" }),
      ...(init.headers ?? {}),
    },
    signal: AbortSignal.timeout(30000),
  });
  const data = (await response.json().catch(() => null)) as { success?: boolean; result?: T } | null;
  if (allow404 && response.status === 404) return null;
  if (!response.ok || data?.success === false) {
    throw new Error(`Cloudflare API ${response.status}: ${errorText(data, response.statusText)}`);
  }
  return (data?.result ?? null) as T | null;
}

async function cfJwtFetch<T>(jwt: string, path: string, body: unknown): Promise<T | null> {
  const response = await fetch(`https://api.cloudflare.com/client/v4${path}`, {
    method: "POST",
    headers: { authorization: `Bearer ${jwt}`, "content-type": "application/json" },
    body: JSON.stringify(body),
    signal: AbortSignal.timeout(30000),
  });
  const data = (await response.json().catch(() => null)) as { success?: boolean; result?: T } | null;
  if (!response.ok || data?.success === false) {
    throw new Error(`Cloudflare asset upload ${response.status}: ${errorText(data, response.statusText)}`);
  }
  return (data?.result ?? null) as T | null;
}

async function ensureProject(config: PublishConfig): Promise<{ subdomain?: string }> {
  const path = `/accounts/${config.accountId}/pages/projects/${encodeURIComponent(config.projectName)}`;
  const existing = await cfFetch<{ subdomain?: string }>(config, path, {}, true);
  if (existing) return existing;
  const created = await cfFetch<{ subdomain?: string }>(config, `/accounts/${config.accountId}/pages/projects`, {
    method: "POST",
    body: JSON.stringify({ name: config.projectName, production_branch: "main" }),
  });
  return created ?? {};
}

async function ensureCustomDomain(config: PublishConfig): Promise<string | undefined> {
  if (!config.customDomain) return undefined;
  const projectPath = `/accounts/${config.accountId}/pages/projects/${encodeURIComponent(config.projectName)}`;
  const domainPath = `${projectPath}/domains/${encodeURIComponent(config.customDomain)}`;
  const existing = await cfFetch<{ status?: string }>(config, domainPath, {}, true);
  if (existing) return existing.status;
  try {
    const created = await cfFetch<{ status?: string }>(config, `${projectPath}/domains`, {
      method: "POST",
      body: JSON.stringify({ name: config.customDomain }),
    });
    return created?.status;
  } catch (error) {
    const retried = await cfFetch<{ status?: string }>(config, domainPath, {}, true);
    if (retried) return retried.status;
    throw error;
  }
}

export function isPublishConfigured(config: PublishConfig): boolean {
  return Boolean(config.accountId && config.apiToken && config.projectName);
}

function isPidAlive(pid: number): boolean {
  if (!Number.isInteger(pid) || pid <= 0) return false;
  try {
    process.kill(pid, 0);
    return true;
  } catch (error) {
    return (error as NodeJS.ErrnoException)?.code === "EPERM";
  }
}

async function isStaleLock(lockPath: string): Promise<boolean> {
  try {
    const info = await stat(lockPath);
    if (Date.now() - info.mtimeMs > PUBLISH_LOCK_STALE_MS) return true;
    const raw = await readFile(lockPath, "utf8");
    const parsed = JSON.parse(raw) as { pid?: unknown };
    if (typeof parsed.pid === "number" && !isPidAlive(parsed.pid)) return true;
    return false;
  } catch (error) {
    return (error as NodeJS.ErrnoException)?.code === "ENOENT";
  }
}

async function withPublishLock<T>(workspaceRoot: string, fn: () => Promise<T>): Promise<T> {
  const root = resolve(workspaceRoot);
  await mkdir(root, { recursive: true });
  const lockPath = join(root, PUBLISH_LOCK_FILE);
  const deadline = Date.now() + PUBLISH_LOCK_WAIT_MS;
  while (true) {
    try {
      const handle = await open(lockPath, "wx", 0o600);
      try {
        await handle.writeFile(JSON.stringify({ pid: process.pid, startedAt: Date.now() }), "utf8");
      } finally {
        await handle.close();
      }
      break;
    } catch (error) {
      if ((error as NodeJS.ErrnoException)?.code !== "EEXIST") throw error;
      if (await isStaleLock(lockPath)) {
        await unlink(lockPath).catch(() => {});
        continue;
      }
      if (Date.now() >= deadline) {
        throw new Error("timed out waiting for another website publish to finish");
      }
      await new Promise((r) => setTimeout(r, PUBLISH_LOCK_POLL_MS));
    }
  }
  try {
    return await fn();
  } finally {
    await unlink(lockPath).catch(() => {});
  }
}

export async function publishWebsites(
  workspaceRoot: string,
  config: PublishConfig,
  requestedSite?: string,
): Promise<PublishResult> {
  if (!isPublishConfigured(config)) {
    throw new Error("Cloudflare Pages is not configured");
  }
  if (!/^[a-z0-9][a-z0-9-]*$/.test(config.projectName)) throw new Error(`invalid Pages project name: ${config.projectName}`);

  return withPublishLock(workspaceRoot, async () => {
    const sites = await listWebsites(workspaceRoot);
    if (!sites.length) throw new Error("there are no websites to publish");
    if (requestedSite && !sites.some((site) => site.name === requestedSite)) {
      throw new Error(`no site named ${requestedSite}`);
    }

    const root = resolve(workspaceRoot);
    const perSite = await Promise.all(
      sites.map(async (site) => {
        const files = await collectFiles(join(root, site.name));
        return Promise.all(
          files.map(async (file) => ({ path: `${site.name}/${file.rel}`, data: await readFile(file.abs) })),
        );
      }),
    );
    const combined: { path: string; data: Buffer }[] = perSite.flat();
    combined.push({ path: "index.html", data: rootIndex(sites.map((site) => site.name)) });
    if (combined.length > 20000) throw new Error("too many files for one Cloudflare Pages deployment");

    const assets = combined.map((file) => ({
      ...file,
      hash: assetHash(file.data, extname(file.path).slice(1)),
    }));
    const project = await ensureProject(config);
    const [tokenResult, domainStatus] = await Promise.all([
      cfFetch<{ jwt?: string }>(
        config,
        `/accounts/${config.accountId}/pages/projects/${encodeURIComponent(config.projectName)}/upload-token`,
      ),
      ensureCustomDomain(config),
    ]);
    const jwt = tokenResult?.jwt;
    if (!jwt) throw new Error("Cloudflare did not return a Pages upload token");

    const hashes = assets.map((asset) => asset.hash);
    const missing = (await cfJwtFetch<string[]>(jwt, "/pages/assets/check-missing", { hashes })) ?? hashes;
    const missingSet = new Set(missing);
    const uploads = assets.filter((asset) => missingSet.has(asset.hash)).sort((a, b) => b.data.byteLength - a.data.byteLength);
    const buckets: typeof uploads[] = [[]];
    let size = 0;
    for (const asset of uploads) {
      let bucket = buckets[buckets.length - 1];
      if (size + asset.data.byteLength > 40 * 1024 * 1024 || bucket.length >= 100) {
        bucket = [];
        buckets.push(bucket);
        size = 0;
      }
      bucket.push(asset);
      size += asset.data.byteLength;
    }
    await Promise.all(
      buckets
        .filter((items) => items.length)
        .map((bucket) =>
          cfJwtFetch(
            jwt,
            "/pages/assets/upload",
            bucket.map((asset) => ({
              key: asset.hash,
              value: asset.data.toString("base64"),
              metadata: { contentType: contentType(asset.path) },
              base64: true,
            })),
          ),
        ),
    );
    await cfJwtFetch(jwt, "/pages/assets/upsert-hashes", { hashes });

    const manifest = Object.fromEntries(assets.map((asset) => [`/${asset.path}`, asset.hash]));
    const form = new FormData();
    form.append("manifest", JSON.stringify(manifest));
    form.append("commit_message", `Publish Atelier site ${requestedSite ?? sites[0].name}`);
    const deployment = await cfFetch<{ url?: string; id?: string }>(
      config,
      `/accounts/${config.accountId}/pages/projects/${encodeURIComponent(config.projectName)}/deployments`,
      { method: "POST", body: form },
    );

    const host = config.customDomain ?? project.subdomain ?? `${config.projectName}.pages.dev`;
    const siteName = requestedSite ?? sites[0].name;
    return {
      files: assets.length,
      sites: sites.map((site) => site.name),
      url: `https://${host.replace(/^https?:\/\//, "").replace(/\/+$/, "")}/${siteName}/`,
      deploymentUrl: deployment?.url,
      customDomainStatus: domainStatus,
    };
  });
}
