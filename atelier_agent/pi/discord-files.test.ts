import assert from "node:assert/strict";
import { mkdtempSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { checkFileLimits, decodeFileContent, MAX_DISCORD_FILE_BYTES, validateFileInput } from "./discord-files.ts";
import { readWebsiteFileBytes, writeSiteFiles } from "./site-publisher.ts";

test("accepts a plain filename and exactly one file source", () => {
  assert.deepEqual(validateFileInput({ filename: "empty.txt", content: "" }), {
    filename: "empty.txt", source: { content: "", encoding: "utf8" },
  });
  assert.deepEqual(validateFileInput({ filename: "download.svg", site: "demo", path: "assets/icon.svg" }), {
    filename: "download.svg", source: { site: "demo", path: "assets/icon.svg" },
  });
  for (const filename of ["", " ", "..", "dir/file", "dir\\file", "bad\nname", "bad\u0085name", "a".repeat(129)]) {
    assert.throws(() => validateFileInput({ filename, content: "" }), /invalid filename/);
  }
  for (const source of [{}, { site: "demo" }, { path: "index.html" },
    { content: "", site: "demo", path: "index.html" }, { site: "demo", path: "index.html", encoding: "utf8" as const }]) {
    assert.throws(() => validateFileInput({ filename: "file.txt", ...source }), /pass either content/);
  }
});

test("decodes UTF-8 and base64 and enforces limits on decoded bytes", () => {
  assert.deepEqual(decodeFileContent("é", "utf8"), Buffer.from([0xc3, 0xa9]));
  assert.deepEqual(decodeFileContent("AA\r\nE=", "base64"), Buffer.from([0, 1]));
  assert.deepEqual(decodeFileContent("AAE", "base64"), Buffer.from([0, 1]));
  for (const invalid of ["a", "AA=", "A===", "AA==!", "AA==AA"]) {
    assert.throws(() => decodeFileContent(invalid, "base64"), /invalid base64 content/);
  }
  assert.equal(decodeFileContent("é".repeat(MAX_DISCORD_FILE_BYTES / 2), "utf8").length, MAX_DISCORD_FILE_BYTES);
  assert.throws(() => decodeFileContent("é".repeat(MAX_DISCORD_FILE_BYTES / 2 + 1), "utf8"), /file exceeds/);
  assert.doesNotThrow(() => checkFileLimits(9, MAX_DISCORD_FILE_BYTES - 1, 1));
  assert.throws(() => checkFileLimits(10, 0, 1), /already queued 10 files/);
  assert.throws(() => checkFileLimits(1, MAX_DISCORD_FILE_BYTES, 1), /total limit/);
});

test("reads saved website bytes, rejecting traversal, external symlinks, and oversized files", async () => {
  const root = mkdtempSync(join(tmpdir(), "atelier-files-test-"));
  try {
    const data = Buffer.from([0, 255, 1]);
    await writeSiteFiles(root, "demo", [
      { path: "index.html", content: "<h1>demo</h1>" },
      { path: "assets/icon.png", content: data.toString("base64"), encoding: "base64" },
    ]);
    assert.deepEqual(await readWebsiteFileBytes(root, "demo", "assets/icon.png", 3), data);
    await assert.rejects(readWebsiteFileBytes(root, "demo", "assets/icon.png", 2), /byte limit/);
    await assert.rejects(readWebsiteFileBytes(root, "demo", "../secret.txt", 10), /invalid file path/);
    const secret = join(root, "secret.txt");
    writeFileSync(secret, "secret");
    symlinkSync(secret, join(root, "demo", "outside.txt"));
    await assert.rejects(readWebsiteFileBytes(root, "demo", "outside.txt", 10), /no file/);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});
