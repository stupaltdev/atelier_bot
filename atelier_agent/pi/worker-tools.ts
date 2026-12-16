import type { ExtensionAPI } from "@punch-bot/cli";
import { Type } from "typebox";
import {
  deleteWorkspaceFile,
  editWorkspaceFile,
  listWorkspace,
  MAX_READ_CHARS,
  readWorkspaceFile,
  writeWorkspaceFile,
} from "./coding-workspace.ts";
import { buildScreenshotToolResult, renderScreenshot } from "./screenshot-renderer.ts";

// Coding workers can only touch files inside their own job workspace. Nothing here runs code.
const jobDir = process.env.ATELIER_JOB_DIR ?? "";
if (!jobDir) throw new Error("ATELIER_JOB_DIR is not set");

function text(value: string) {
  return { content: [{ type: "text" as const, text: value }], details: {} };
}

export default function (pi: ExtensionAPI) {
  pi.registerTool({
    name: "list_files",
    label: "List files",
    description: "List every file in your workspace with its size in bytes.",
    promptSnippet: "List the files in your workspace",
    parameters: Type.Object({}),
    async execute() {
      const entries = await listWorkspace(jobDir);
      if (!entries.length) return text("the workspace is empty");
      return text(entries.map((entry) => `${entry.path} (${entry.bytes} bytes)`).join("\n"));
    },
  });

  pi.registerTool({
    name: "read_file",
    label: "Read file",
    description: `Read a text file from your workspace. Returns up to ${MAX_READ_CHARS} characters per call; use offset to continue.`,
    promptSnippet: "Read a file from your workspace",
    parameters: Type.Object({
      path: Type.String({ description: "Relative path inside the workspace" }),
      offset: Type.Optional(Type.Integer({ minimum: 0, description: "Character offset to start from" })),
      limit: Type.Optional(Type.Integer({ minimum: 1, maximum: MAX_READ_CHARS })),
    }),
    async execute(_toolCallId, params) {
      return text(await readWorkspaceFile(jobDir, params.path, params.offset, params.limit));
    },
  });

  pi.registerTool({
    name: "write_file",
    label: "Write file",
    description: "Create or overwrite a text file in your workspace with its complete content. Parent folders are created.",
    promptSnippet: "Create or overwrite a file in your workspace",
    parameters: Type.Object({
      path: Type.String({ description: "Relative path inside the workspace, e.g. src/main.py" }),
      content: Type.String({ description: "Complete file content" }),
    }),
    async execute(_toolCallId, params) {
      const rel = await writeWorkspaceFile(jobDir, params.path, params.content);
      return text(`wrote ${rel}`);
    },
  });

  pi.registerTool({
    name: "edit_file",
    label: "Edit file",
    description:
      "Replace exact text in a workspace file. old_text must match exactly once unless replace_all is true; include enough surrounding lines to make it unique.",
    promptSnippet: "Replace exact text in a workspace file",
    parameters: Type.Object({
      path: Type.String({ description: "Relative path inside the workspace" }),
      old_text: Type.String({ description: "Exact text to replace" }),
      new_text: Type.String({ description: "Replacement text" }),
      replace_all: Type.Optional(Type.Boolean()),
    }),
    async execute(_toolCallId, params) {
      const result = await editWorkspaceFile(jobDir, params.path, params.old_text, params.new_text, params.replace_all);
      return text(`edited ${result.path} (${result.replacements} replacement${result.replacements === 1 ? "" : "s"})`);
    },
  });

  pi.registerTool({
    name: "delete_file",
    label: "Delete file",
    description: "Delete a file from your workspace.",
    promptSnippet: "Delete a file from your workspace",
    parameters: Type.Object({ path: Type.String({ description: "Relative path inside the workspace" }) }),
    async execute(_toolCallId, params) {
      return text(`deleted ${await deleteWorkspaceFile(jobDir, params.path)}`);
    },
  });

  pi.registerTool({
    name: "render_screenshot",
    label: "Render screenshot",
    description:
      "Render an HTML/SVG file from your workspace (or inline HTML/SVG) to a PNG screenshot using a lightweight offline HTML/CSS engine (no browser, no JS execution), returning both the image and layout measurements (content height, horizontal overflow, text collisions, landmark y-positions). Pages render as if served under a subpath, so root-absolute links fail like they would on a published site, and remote URLs never load.",
    promptSnippet: "Render a workspace HTML/SVG page to a PNG screenshot with layout checks",
    promptGuidelines: [
      "Use render_screenshot at width 1200 (height 900) and width 390 (height 844) after writing or editing UI files so you can inspect the rendered layout visually.",
    ],
    parameters: Type.Object({
      path: Type.Optional(Type.String({ description: "Relative file path inside your workspace (default: index.html)" })),
      html: Type.Optional(Type.String({ description: "Inline HTML or SVG markup to render instead of reading a file" })),
      width: Type.Optional(Type.Integer({ minimum: 200, maximum: 2000, default: 1200, description: "Viewport width in CSS px" })),
      height: Type.Optional(Type.Integer({ minimum: 100, maximum: 4000, default: 900, description: "Viewport height in CSS px (ignored when full_page is true)" })),
      full_page: Type.Optional(Type.Boolean({ default: false, description: "Capture full content height (up to 4000px) instead of fixed viewport height" })),
      color_scheme: Type.Optional(Type.Union([Type.Literal("light"), Type.Literal("dark")], { default: "light", description: "Drives prefers-color-scheme media queries" })),
      scale: Type.Optional(Type.Number({ minimum: 0.5, maximum: 2, default: 1, description: "Device pixel ratio (0.5 to 2)" })),
    }),
    async execute(_toolCallId, params, signal, _onUpdate, ctx) {
      const result = await renderScreenshot(
        {
          html: params.html,
          root_dir: jobDir,
          path: params.path,
          width: params.width,
          height: params.height,
          full_page: params.full_page,
          color_scheme: params.color_scheme,
          scale: params.scale,
        },
        signal,
      );
      const modelSupportsImages = !ctx?.model || ctx.model.input.includes("image");
      return buildScreenshotToolResult(result, { modelSupportsImages });
    },
  });
}
