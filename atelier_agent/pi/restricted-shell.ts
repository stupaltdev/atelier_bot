import { spawn } from "node:child_process";
import { existsSync, mkdirSync } from "node:fs";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";

const MAX_OUTPUT_BYTES = 16 * 1024;
const TRUNCATED = "\n[output truncated]";
const LAUNCHER = fileURLToPath(new URL("./restricted-shell.py", import.meta.url));
const PYTHON = existsSync("/usr/local/bin/python3") ? "/usr/local/bin/python3" : "/usr/bin/python3";

const OPTIONS = new Map(Object.entries({
  echo: "n e E", printf: "", cat: "A b e E n s t T v",
  head: "c: n: bytes: lines:", tail: "c: n: bytes: lines:",
  wc: "c l m w L bytes chars lines words max-line-length",
  sort: "b d f g h i M n r s u V c C k: t:",
  uniq: "c d D i u f: s: w:", cut: "b: c: d: f: s z complement",
  tr: "c C d s t", grep: "E F G P i v w x c l L n H h o q s a b z Z r R e: A: B: C: m:",
  rev: "", fold: "b s w:", fmt: "c s t u w: g: p:",
  column: "t x c: s: o:", nl: "b: d: f: h: i: l: n: p s: v: w:",
  paste: "s z d:", comm: "1 2 3 check-order nocheck-order total",
  diff: "a b B c i q r s u w y U: W:", cmp: "b l s i: n:",
  strings: "a d f t: n: e:", od: "A: j: N: t: v",
  hexdump: "b c C d o x v n: s: e:", base64: "d i w:",
  md5sum: "b t", sha256sum: "b t", sha512sum: "b t", cksum: "",
  bc: "l q s w", expr: "", seq: "w f: s:", factor: "",
  date: "u I R utc universal r: d: date: reference:", cal: "3 m y",
  uname: "a s n r v m p i o", arch: "", nproc: "all ignore:",
  ls: "a A d F h i l L n R r S t U 1", pwd: "L P",
  find: "", stat: "L f t c: format: printf:", file: "b h i L N p s z",
  mkdir: "p v", touch: "a c m", cp: "i n v", mv: "i n v",
  rm: "f i I r R v", du: "a b c h k m s S x d:",
}));

const FIND_TESTS = new Set(["-name", "-iname", "-path", "-ipath", "-type", "-mindepth", "-maxdepth", "-size", "-mtime", "-mmin"]);
const FIND_ACTIONS = new Set(["-print", "-print0", "-ls", "-empty", "-depth", "-prune", "-o", "-a", "-not", "!"]);

function tokenize(command: string): string[][] {
  if (!command.trim()) throw new Error("enter a command");
  if (command.length > 1000) throw new Error("command exceeds 1000 characters");
  if (/[;&`$<>\n\r\0(){}]/.test(command)) throw new Error("shell metacharacters are not allowed");

  const stages: string[][] = [[]];
  let quote = "";
  let word: string | undefined;
  const flush = () => {
    if (word !== undefined) stages.at(-1)!.push(word);
    word = undefined;
  };
  for (const char of command) {
    if (quote) {
      if (char === quote) quote = "";
      else word += char;
    } else if (char === "'" || char === '"') {
      quote = char;
      word ??= "";
    } else if (char === "|") {
      flush();
      if (!stages.at(-1)!.length) throw new Error("empty pipeline stage");
      if (stages.length === 6) throw new Error("at most six pipeline stages are allowed");
      stages.push([]);
    } else if (char === " " || char === "\t") {
      flush();
    } else {
      word = (word ?? "") + char;
    }
  }
  if (quote) throw new Error("unclosed quote");
  flush();
  if (!stages.at(-1)!.length) throw new Error("empty pipeline stage");
  return stages;
}

function validate([cmd, ...args]: string[]): void {
  const allowed = OPTIONS.get(cmd);
  if (allowed === undefined) throw new Error(`command not allowed: ${cmd}`);
  const reject = (flag: string) => { throw new Error(`option not allowed for ${cmd}: ${flag}`); };
  if (cmd === "find") {
    let expression = false;
    for (let i = 0; i < args.length; i++) {
      const arg = args[i]!;
      if (!expression && !arg.startsWith("-") && arg !== "!") continue;
      expression = true;
      if (FIND_ACTIONS.has(arg)) continue;
      if (!FIND_TESTS.has(arg) || i + 1 === args.length) reject(arg);
      i++;
    }
    return;
  }
  if (cmd === "echo" || cmd === "printf" || cmd === "expr") return;

  const flags = new Set(allowed.split(" "));
  for (let i = 0; i < args.length; i++) {
    const arg = args[i]!;
    if (arg === "--") break;
    if (!arg.startsWith("-") || arg === "-" || (["seq", "factor"].includes(cmd) && /^-\d/.test(arg))) continue;
    if (arg.startsWith("--")) {
      const [flag] = arg.slice(2).split("=", 1);
      if (flags.has(`${flag}:`)) {
        if (arg.includes("=")) throw new Error("pass option values as separate arguments");
        if (++i >= args.length) reject(arg);
      } else if (!flags.has(flag!)) {
        reject(arg);
      }
    } else {
      const shortFlags = arg.slice(1);
      for (let j = 0; j < shortFlags.length; j++) {
        const flag = shortFlags[j]!;
        if (flags.has(`${flag}:`)) {
          if (j + 1 !== shortFlags.length) throw new Error("pass option values as separate arguments");
          if (++i >= args.length) reject(arg);
          break;
        }
        if (!flags.has(flag)) reject(arg);
      }
    }
  }
}

export async function runRestrictedShell(
  sandboxDir: string,
  command: string,
  timeoutMs = 5000,
  signal?: AbortSignal,
): Promise<string> {
  if (!sandboxDir) throw new Error("ATELIER_SHELL_DIR is not set");
  if (!Number.isInteger(timeoutMs) || timeoutMs < 100 || timeoutMs > 10000) {
    throw new Error("timeout must be an integer between 100 and 10000 milliseconds");
  }
  const stages = tokenize(command);
  for (const stage of stages) validate(stage);
  if (signal?.aborted) throw new Error("command cancelled");
  if (process.platform !== "linux") throw new Error("restricted shell requires Linux");

  const root = resolve(sandboxDir);
  mkdirSync(root, { recursive: true, mode: 0o700 });
  return new Promise((resolveResult, reject) => {
    const child = spawn(PYTHON, ["-I", "-S", LAUNCHER, root, String(timeoutMs), JSON.stringify(stages)], {
      shell: false,
      detached: true,
      cwd: root,
      stdio: ["ignore", "pipe", "pipe"],
      env: {
        PATH: "/usr/local/bin:/usr/bin:/bin",
        HOME: root,
        TMPDIR: resolve(root, ".tmp"),
        LANG: "C.UTF-8",
        LC_ALL: "C.UTF-8",
        TERM: "dumb",
        NO_COLOR: "1",
      },
    });
    const chunks: Buffer[] = [];
    let size = 0;
    let truncated = false;
    let stopped: string | undefined;
    const collect = (chunk: Buffer) => {
      if (chunk.length > MAX_OUTPUT_BYTES - size) truncated = true;
      const captured = chunk.subarray(0, MAX_OUTPUT_BYTES - size);
      if (!captured.length) return;
      chunks.push(captured);
      size += captured.length;
    };
    child.stdout.on("data", collect);
    child.stderr.on("data", collect);
    const stop = (reason: string) => {
      stopped ??= reason;
      if (child.pid === undefined) return;
      try {
        process.kill(-child.pid, "SIGKILL");
      } catch (error) {
        if ((error as NodeJS.ErrnoException).code !== "ESRCH") reject(error);
      }
    };
    const abort = () => stop("command cancelled");
    const timer = setTimeout(() => stop("command timed out"), timeoutMs);
    signal?.addEventListener("abort", abort, { once: true });
    child.once("error", (error) => {
      reject(new Error(`could not start restricted shell: ${(error as NodeJS.ErrnoException).code ?? "unknown error"}`));
    });
    child.once("close", (code, termSignal) => {
      clearTimeout(timer);
      signal?.removeEventListener("abort", abort);
      if (stopped) return reject(new Error(stopped));
      if (termSignal === "SIGKILL") return reject(new Error("command timed out"));
      const decoded = Buffer.from(Buffer.concat(chunks, size).toString("utf8"));
      const status = code === 0 ? "" : `command exited with status ${code ?? termSignal}: `;
      const limit = MAX_OUTPUT_BYTES - status.length;
      const value = truncated || decoded.length > limit
        ? new TextDecoder().decode(decoded.subarray(0, limit - TRUNCATED.length), { stream: true }) + TRUNCATED
        : decoded.toString();
      if (code !== 0) {
        return reject(new Error(value ? status + value.trimEnd() : status.slice(0, -2)));
      }
      resolveResult(value);
    });
  });
}
