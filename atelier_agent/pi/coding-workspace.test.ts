import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import {
  deleteWorkspaceFile,
  editWorkspaceFile,
  listWorkspace,
  MAX_WORKSPACE_FILE_BYTES,
  readWorkspaceFile,
  writeWorkspaceFile,
} from "./coding-workspace.ts";

function workspace() {
  const base = mkdtempSync(join(tmpdir(), "nib-job-"));
  const root = join(base, "work");
  mkdirSync(root);
  return { base, root, done: () => rmSync(base, { recursive: true, force: true }) };
}

test("writes, lists, reads, edits and deletes files inside the workspace", async () => {
  const ws = workspace();
  try {
    assert.equal(await writeWorkspaceFile(ws.root, "src/main.py", "print('a')\nprint('a')\n"), "src/main.py");
    await writeWorkspaceFile(ws.root, "README.md", "hi");
    assert.deepEqual(await listWorkspace(ws.root), [
      { path: "README.md", bytes: 2 },
      { path: "src/main.py", bytes: 22 },
    ]);
    await assert.rejects(editWorkspaceFile(ws.root, "src/main.py", "'a'", "'b'"), /matches 2 places/);
    await assert.rejects(editWorkspaceFile(ws.root, "src/main.py", "nope", "x"), /not found/);
    assert.deepEqual(await editWorkspaceFile(ws.root, "src/main.py", "'a'", "'$&b'", true), {
      path: "src/main.py",
      replacements: 2,
    });
    assert.equal(await readWorkspaceFile(ws.root, "src/main.py"), "print('$&b')\nprint('$&b')\n");
    assert.match(await readWorkspaceFile(ws.root, "src/main.py", 0, 5), /^print\n\[21 more characters, read again with offset 5\]$/);
    assert.equal(await deleteWorkspaceFile(ws.root, "README.md"), "README.md");
    assert.deepEqual((await listWorkspace(ws.root)).map((e) => e.path), ["src/main.py"]);
  } finally {
    ws.done();
  }
});

test("rejects paths that escape the workspace", async () => {
  const ws = workspace();
  try {
    writeFileSync(join(ws.base, "secret.txt"), "secret");
    symlinkSync(ws.base, join(ws.root, "up"));
    symlinkSync(join(ws.base, "secret.txt"), join(ws.root, "link.txt"));
    for (const path of ["../secret.txt", "a/../../secret.txt", "", "up/secret.txt", "link.txt"]) {
      await assert.rejects(readWorkspaceFile(ws.root, path), /invalid file path/);
      await assert.rejects(writeWorkspaceFile(ws.root, path, "x"), /invalid file path/);
    }
    assert.equal(readFileSync(join(ws.base, "secret.txt"), "utf8"), "secret");
    assert.equal(await writeWorkspaceFile(ws.root, "/abs.txt", "x"), "abs.txt");
  } finally {
    ws.done();
  }
});

test("enforces size limits", async () => {
  const ws = workspace();
  try {
    await assert.rejects(writeWorkspaceFile(ws.root, "big.txt", "x".repeat(MAX_WORKSPACE_FILE_BYTES + 1)), /over/);
  } finally {
    ws.done();
  }
});
