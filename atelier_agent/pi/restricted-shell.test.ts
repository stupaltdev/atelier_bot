import assert from "node:assert/strict";
import { chmodSync, linkSync, mkdirSync, mkdtempSync, rmSync, symlinkSync, truncateSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test, type TestContext } from "node:test";
import { runRestrictedShell } from "./restricted-shell.ts";

function workspace(t: TestContext): string {
  const dir = mkdtempSync(join(tmpdir(), "nib-shell-test-"));
  t.after(() => rmSync(dir, { force: true, recursive: true }));
  return dir;
}

test("runs simple utilities and pipes with literal quoted arguments", async (t) => {
  const dir = workspace(t);
  assert.equal(await runRestrictedShell(dir, "echo hello | tr a-z A-Z"), "HELLO\n");
  assert.equal((await runRestrictedShell(dir, "seq 1 5 | wc -l")).trim(), "5");
  assert.equal(await runRestrictedShell(dir, "printf '%s %s' 'a | b' \"\""), "a | b ");
  assert.equal(await runRestrictedShell(dir, "seq 1 1000000 | head -n 1"), "1\n");
});

test("creates, reads, lists, copies and removes files inside the workspace", async (t) => {
  const dir = join(workspace(t), "new");
  assert.equal(await runRestrictedShell(dir, "mkdir -p 'sub dir'/nested"), "");
  assert.equal(await runRestrictedShell(dir, "touch 'sub dir'/empty"), "");
  assert.equal(await runRestrictedShell(dir, "cat 'sub dir'/empty"), "");
  writeFileSync(join(dir, "sub dir", "sample"), "sample\n");
  assert.equal(await runRestrictedShell(dir, "cp 'sub dir'/sample file"), "");
  assert.equal(await runRestrictedShell(dir, "cat file"), "sample\n");
  assert.equal(await runRestrictedShell(dir, "ls 'sub dir'"), "empty\nnested\nsample\n");
  assert.equal(await runRestrictedShell(dir, "find . -name file -print"), "./file\n");
  assert.equal(await runRestrictedShell(dir, "rm file"), "");
  await assert.rejects(runRestrictedShell(dir, "cat file"), /No such file/);
});

test("rejects unsupported commands, invalid pipelines and shell syntax", async (t) => {
  const dir = workspace(t);
  for (const cmd of ["sh", "bash", "python3", "node", "curl", "env", "awk", "sed"]) {
    await assert.rejects(runRestrictedShell(dir, cmd), /command not allowed/);
  }
  for (const syntax of [";", "&&", "&", "$(echo hi)", "`echo hi`", ">", "<", "$VAR", "${VAR}", "\n", "\r", "\0", "(", "}", "';'"]) {
    await assert.rejects(runRestrictedShell(dir, `echo ${syntax} hi`), /metacharacters/);
  }
  for (const command of ["echo hi || cat", "| cat", "echo hi |", "echo '"]) {
    await assert.rejects(runRestrictedShell(dir, command), /empty pipeline|unclosed quote/);
  }
  await assert.rejects(runRestrictedShell(dir, " "), /enter a command/);
  await assert.rejects(runRestrictedShell("", "echo hello"), /ATELIER_SHELL_DIR/);
  await assert.rejects(runRestrictedShell(dir, "echo x" + "x".repeat(1000)), /1000 characters/);
  await assert.rejects(runRestrictedShell(dir, Array(7).fill("cat").join(" | ")), /six pipeline stages/);
  await assert.rejects(runRestrictedShell(dir, "echo hello", 99), /timeout must be an integer/);
});

test("blocks dangerous options, absolute paths and parent traversal", async (t) => {
  const dir = workspace(t);
  for (const cmd of ["cat /etc/passwd", "cat /data/atelier.sqlite", "cat ~/file", "cat ../file", "cat sub/../file"]) {
    await assert.rejects(runRestrictedShell(dir, cmd), /use relative paths/);
  }
  for (const option of ["exec", "execdir", "ok", "okdir", "fprint", "fprintf", "fls", "delete"]) {
    await assert.rejects(runRestrictedShell(dir, `find . -${option} file`), /option not allowed/);
  }
  for (const cmd of ["cp --symbolic-link src dest", "sort -o file", "date --set today", "diff --from-file=file .", "md5sum --check manifest"]) {
    await assert.rejects(runRestrictedShell(dir, cmd), /option not allowed/);
  }
});

test("rejects nonprivate workspaces, symlinks and hard links", async (t) => {
  const dir = workspace(t);
  const outside = join(workspace(t), "file");
  writeFileSync(outside, "outside workspace");
  symlinkSync(outside, join(dir, "away"));
  await assert.rejects(runRestrictedShell(dir, "cat away"), /links and special files/);
  rmSync(join(dir, "away"));
  linkSync(outside, join(dir, "away"));
  await assert.rejects(runRestrictedShell(dir, "cat away"), /links and special files/);
  rmSync(join(dir, "away"));
  mkdirSync(join(dir, "public"));
  chmodSync(join(dir, "public"), 0o755);
  await assert.rejects(runRestrictedShell(join(dir, "public"), "ls"), /private directory/);
  symlinkSync(dir, join(dir, "alias"));
  await assert.rejects(runRestrictedShell(join(dir, "alias"), "ls"), /not a symlink/);
});

test("refuses to exceed the workspace quota", async (t) => {
  const dir = workspace(t);
  const big = join(dir, "big");
  writeFileSync(big, "");
  truncateSync(big, 6 * 1024 * 1024);
  await assert.rejects(runRestrictedShell(dir, "cp big copy"), /quota exceeded/);
  truncateSync(big, 11 * 1024 * 1024);
  await assert.rejects(runRestrictedShell(dir, "ls"), /quota exceeded/);
  rmSync(big);
  await assert.rejects(runRestrictedShell(dir, "mkdir -p " + Array(101).fill("d").join("/")), /quota exceeded/);
  for (let i = 0; i < 100; i++) writeFileSync(join(dir, String(i)), "");
  await assert.rejects(runRestrictedShell(dir, "ls"), /quota exceeded/);
});

test("does not inherit environment variables", async (t) => {
  const dir = workspace(t);
  const previous = process.env.TZ;
  process.env.TZ = "NIBSECRET-10";
  try {
    assert.notEqual((await runRestrictedShell(dir, "date +%Z")).trim(), "NIBSECRET");
  } finally {
    if (previous === undefined) delete process.env.TZ;
    else process.env.TZ = previous;
  }
});

test("times out the pipeline and lets the next call proceed", async (t) => {
  const dir = workspace(t);
  await assert.rejects(runRestrictedShell(dir, "seq 1 999999999 | wc -l", 300), /timed out/);
  assert.equal(await runRestrictedShell(dir, "echo ready"), "ready\n");
});

test("truncates combined output, including invalid UTF-8", async (t) => {
  const dir = workspace(t);
  writeFileSync(join(dir, "binary"), Buffer.alloc(6000, 0xff));
  for (const command of ["seq 1 20000", "cat binary"]) {
    const output = await runRestrictedShell(dir, command);
    assert.match(output, /\[output truncated\]$/);
    assert.ok(Buffer.byteLength(output) <= 16 * 1024);
  }
});
