import { existsSync } from "node:fs";
import { lstat, mkdir, readdir, readFile, realpath, rm, stat, writeFile } from "node:fs/promises";
import { dirname, join, relative, resolve, sep } from "node:path";
import { validateRelativePath } from "./site-publisher.ts";

export const MAX_WORKSPACE_FILES = 200;
export const MAX_WORKSPACE_FILE_BYTES = 1024 * 1024;
export const MAX_WORKSPACE_BYTES = 20 * 1024 * 1024;
export const MAX_READ_CHARS = 60_000;

export interface WorkspaceEntry {
  path: string;
  bytes: number;
}

// Every path stays inside the job's workspace, including through symlinks.
async function resolveInside(root: string, rawPath: string): Promise<{ rel: string; abs: string }> {
  const rel = validateRelativePath(rawPath);
  const realRoot = await realpath(root);
  const abs = resolve(realRoot, rel);
  if (!abs.startsWith(realRoot + sep)) throw new Error(`invalid file path: ${rawPath}`);
  let probe = abs;
  while (!existsSync(probe)) probe = dirname(probe);
  const realProbe = await realpath(probe);
  if (realProbe !== realRoot && !realProbe.startsWith(realRoot + sep)) throw new Error(`invalid file path: ${rawPath}`);
  if (existsSync(abs) && (await lstat(abs)).isSymbolicLink()) throw new Error(`invalid file path: ${rawPath}`);
  return { rel, abs };
}

export async function listWorkspace(root: string): Promise<WorkspaceEntry[]> {
  const out: WorkspaceEntry[] = [];
  async function walk(dir: string): Promise<void> {
    for (const entry of await readdir(dir, { withFileTypes: true })) {
      const abs = join(dir, entry.name);
      if (entry.isDirectory()) await walk(abs);
      else if (entry.isFile()) out.push({ path: relative(root, abs).split(sep).join("/"), bytes: (await stat(abs)).size });
    }
  }
  if (existsSync(root)) await walk(root);
  return out.sort((a, b) => a.path.localeCompare(b.path));
}

async function checkLimits(root: string, rel: string, bytes: number): Promise<void> {
  if (bytes > MAX_WORKSPACE_FILE_BYTES) throw new Error(`${rel} is over ${MAX_WORKSPACE_FILE_BYTES} bytes`);
  const others = (await listWorkspace(root)).filter((entry) => entry.path !== rel);
  if (others.length + 1 > MAX_WORKSPACE_FILES) throw new Error(`too many files: max ${MAX_WORKSPACE_FILES}`);
  const total = others.reduce((sum, entry) => sum + entry.bytes, 0) + bytes;
  if (total > MAX_WORKSPACE_BYTES) throw new Error(`workspace is over ${MAX_WORKSPACE_BYTES} bytes`);
}

export async function writeWorkspaceFile(root: string, rawPath: string, content: string): Promise<string> {
  const { rel, abs } = await resolveInside(root, rawPath);
  const data = Buffer.from(content, "utf8");
  await checkLimits(root, rel, data.byteLength);
  await mkdir(dirname(abs), { recursive: true, mode: 0o700 });
  await writeFile(abs, data, { mode: 0o600 });
  return rel;
}

export async function readWorkspaceFile(root: string, rawPath: string, offset = 0, limit = MAX_READ_CHARS): Promise<string> {
  const { rel, abs } = await resolveInside(root, rawPath);
  if (!existsSync(abs) || !(await stat(abs)).isFile()) throw new Error(`no file named ${rel}`);
  const content = await readFile(abs, "utf8");
  const start = Math.max(0, Math.floor(offset));
  const size = Math.min(MAX_READ_CHARS, Math.max(1, Math.floor(limit)));
  const chunk = content.slice(start, start + size);
  const rest = content.length - start - chunk.length;
  return rest > 0 ? `${chunk}\n[${rest} more characters, read again with offset ${start + chunk.length}]` : chunk;
}

export async function editWorkspaceFile(
  root: string,
  rawPath: string,
  oldText: string,
  newText: string,
  replaceAll = false,
): Promise<{ path: string; replacements: number }> {
  const { rel, abs } = await resolveInside(root, rawPath);
  if (!existsSync(abs)) throw new Error(`no file named ${rel}`);
  if (!oldText) throw new Error("old_text must not be empty");
  const content = await readFile(abs, "utf8");
  const count = content.split(oldText).length - 1;
  if (count === 0) throw new Error(`old_text not found in ${rel}`);
  if (count > 1 && !replaceAll) {
    throw new Error(`old_text matches ${count} places in ${rel}; add surrounding lines or pass replace_all`);
  }
  const next = replaceAll ? content.split(oldText).join(newText) : content.replace(oldText, () => newText);
  const data = Buffer.from(next, "utf8");
  await checkLimits(root, rel, data.byteLength);
  await writeFile(abs, data, { mode: 0o600 });
  return { path: rel, replacements: replaceAll ? count : 1 };
}

export async function deleteWorkspaceFile(root: string, rawPath: string): Promise<string> {
  const { rel, abs } = await resolveInside(root, rawPath);
  if (!existsSync(abs) || !(await stat(abs)).isFile()) throw new Error(`no file named ${rel}`);
  await rm(abs);
  return rel;
}
