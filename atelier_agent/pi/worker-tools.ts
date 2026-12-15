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
}
