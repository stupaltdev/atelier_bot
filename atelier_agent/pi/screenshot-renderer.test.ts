import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { buildScreenshotToolResult, formatScreenshotSummary, renderScreenshot } from "./screenshot-renderer.ts";

const repoRoot = resolve(fileURLToPath(new URL("../..", import.meta.url)));
const venvPython = join(repoRoot, ".venv", "bin", "python");
if (!process.env.ATELIER_PYTHON && existsSync(venvPython)) {
  process.env.ATELIER_PYTHON = venvPython;
}

test("renderScreenshot renders inline HTML to PNG with layout metrics", async () => {
  const html = `<!doctype html>
<html><head><style>
* { box-sizing: border-box; margin: 0; padding: 0; }
body { font-family: sans-serif; padding: 24px; background: #f7f4ee; color: #161614; }
h1 { font-size: 28px; margin-bottom: 12px; }
</style></head><body><header><h1>Hello Nib</h1></header><main><p>Clean layout</p></main></body></html>`;

  const result = await renderScreenshot({ html, width: 800, height: 400 });
  assert.equal(result.mime_type, "image/png");
  assert.equal(result.width, 800);
  assert.equal(result.height, 400);
  assert.equal(result.overflow_x, false);
  assert.deepEqual(result.collisions, []);
  const png = Buffer.from(result.data_base64, "base64");
  assert.deepEqual(png.subarray(0, 8), Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]));

  const visionRes = buildScreenshotToolResult(result, { modelSupportsImages: true });
  assert.equal(visionRes.content.length, 2);
  assert.equal(visionRes.content[0].type, "text");
  assert.equal(visionRes.content[1].type, "image");

  const textOnlyRes = buildScreenshotToolResult(result, { modelSupportsImages: false, extraNote: "queued Discord attachment: preview.png" });
  assert.equal(textOnlyRes.content.length, 1);
  assert.match(textOnlyRes.content[0].text, /queued Discord attachment: preview\.png/);
  assert.match(textOnlyRes.content[0].text, /does not support images/);
});

test("renderScreenshot loads local workspace CSS and reports overflow/collisions in summary", async () => {
  const dir = await mkdtemp(join(tmpdir(), "nib-shot-"));
  try {
    await writeFile(
      join(dir, "style.css"),
      `body { margin: 0; position: relative; font-family: sans-serif; }
       .wide { width: 600px; height: 40px; background: #c83e2b; color: #fff; }
       .o1 { position: absolute; top: 10px; left: 10px; }
       .o2 { position: absolute; top: 12px; left: 14px; }`,
    );
    await writeFile(
      join(dir, "index.html"),
      `<!doctype html><html><head><link rel="stylesheet" href="style.css"></head>
       <body><div class="wide">Too wide</div><div class="o1">Overlap A</div><div class="o2">Overlap B</div></body></html>`,
    );

    const result = await renderScreenshot({ root_dir: dir, path: "index.html", width: 390, height: 300 });
    assert.equal(result.overflow_x, true);
    assert.ok(result.collisions.length >= 1);
    const summary = formatScreenshotSummary(result);
    assert.match(summary, /overflow_x: possible/);
    assert.match(summary, /collisions \(/);
  } finally {
    await rm(dir, { recursive: true, force: true });
  }
});
