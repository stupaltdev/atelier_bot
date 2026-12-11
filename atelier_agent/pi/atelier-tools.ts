import type { ExtensionAPI } from "@punch-bot/cli";
import { Type } from "typebox";
import { existsSync, readdirSync, readFileSync, realpathSync, statSync } from "node:fs";
import { delimiter, extname, join, relative, sep } from "node:path";
import { DatabaseSync } from "node:sqlite";

const dbPath = process.env.ATELIER_DB;
if (!dbPath) throw new Error("ATELIER_DB is not set");
// Discord snowflakes exceed Number.MAX_SAFE_INTEGER, so ids are bound as BigInt.
const rawGuildId = process.env.ATELIER_GUILD_ID ?? "";
if (!/^\d+$/.test(rawGuildId)) throw new Error("ATELIER_GUILD_ID is not set");
const guildId = BigInt(rawGuildId);

const db = new DatabaseSync(dbPath);
db.exec("PRAGMA busy_timeout=5000");

// Skill folders the bot passes in. load_skill can read .md/.txt files inside them and nothing else.
const skillRoots = (process.env.ATELIER_SKILL_DIRS ?? "").split(delimiter).filter((dir) => dir && existsSync(dir));
const SKILL_NAME = /^[a-z0-9][a-z0-9-]{0,63}$/;
const SKILL_FILE_MAX = 40000;

// Later roots win, matching the bot's skill index (the owner's skills override bundled ones).
function skillDir(name: string): string | undefined {
  if (!SKILL_NAME.test(name)) return undefined;
  return skillRoots
    .map((root) => join(root, name))
    .reverse()
    .find((dir) => existsSync(join(dir, "SKILL.md")));
}

function skillFiles(dir: string, sub = ""): string[] {
  return readdirSync(join(dir, sub), { withFileTypes: true }).flatMap((entry) => {
    const rel = sub ? `${sub}/${entry.name}` : entry.name;
    if (entry.isDirectory()) return sub.split("/").length < 3 ? skillFiles(dir, rel) : [];
    return entry.isFile() && [".md", ".txt"].includes(extname(entry.name)) ? [rel] : [];
  });
}

// Exa's hosted MCP endpoint works without a key (rate limited); a key only raises the limits.
const EXA_MCP_URL = "https://mcp.exa.ai/mcp";

// The endpoint answers with plain JSON or an SSE stream of JSON-RPC messages.
function mcpText(body: string): string | undefined {
  const payloads = [body.trim(), ...body.split("\n").filter((l) => l.startsWith("data: ")).map((l) => l.slice(6))];
  for (const payload of payloads) {
    if (!payload.startsWith("{")) continue;
    try {
      const data = JSON.parse(payload) as {
        result?: { content?: { text?: string }[] };
        error?: { message?: string };
      };
      if (data.error) throw new Error(`Exa search failed: ${data.error.message ?? "unknown error"}`);
      const text = data.result?.content?.find((item) => item.text)?.text;
      if (text) return text;
    } catch (error) {
      if (error instanceof SyntaxError) continue;
      throw error;
    }
  }
  return undefined;
}

interface MemoryRow {
  id: number;
  content: string;
  created_at: number;
}

interface MessageRow {
  channel_name: string;
  author_name: string;
  content: string;
  created_at: number;
}

function text(value: string) {
  return { content: [{ type: "text" as const, text: value }], details: {} };
}

function dateOnly(seconds: number): string {
  return new Date(seconds * 1000).toISOString().slice(0, 10);
}

function dateTime(seconds: number): string {
  return new Date(seconds * 1000).toISOString().slice(0, 16).replace("T", " ");
}

// Escape LIKE metacharacters; paired with ESCAPE '\' in the query.
function likePattern(query: string): string {
  return `%${query.replace(/[\\%_]/g, (c) => `\\${c}`)}%`;
}

// Each word becomes a quoted FTS5 string, OR-joined, so user text is never read as FTS syntax.
function ftsQuery(query: string): string {
  return query
    .split(/\s+/)
    .filter(Boolean)
    .map((word) => `"${word.replace(/"/g, '""')}"`)
    .join(" OR ");
}

function truncate(value: string, cap: number): string {
  return value.length > cap ? `${value.slice(0, cap - 12)}\n[truncated]` : value;
}

export default function (pi: ExtensionAPI) {
  pi.registerTool({
    name: "web_search",
    label: "Web search",
    description: "Search the web for current information",
    promptSnippet: "Search the web for current information or references",
    parameters: Type.Object({
      query: Type.String({ description: "Search query" }),
      numResults: Type.Optional(Type.Number({ minimum: 1, maximum: 10, default: 5 })),
    }),
    async execute(_toolCallId, params) {
      const apiKey = process.env.EXA_API_KEY;
      const url = apiKey ? `${EXA_MCP_URL}?exaApiKey=${encodeURIComponent(apiKey)}` : EXA_MCP_URL;
      const response = await fetch(url, {
        method: "POST",
        headers: { "content-type": "application/json", accept: "application/json, text/event-stream" },
        body: JSON.stringify({
          jsonrpc: "2.0",
          id: 1,
          method: "tools/call",
          params: {
            name: "web_search_exa",
            arguments: {
              query: params.query,
              type: "auto",
              numResults: params.numResults ?? 5,
              livecrawl: "fallback",
              contextMaxCharacters: 6000,
            },
          },
        }),
        signal: AbortSignal.timeout(25000),
      });
      if (!response.ok) {
        const reason = response.status === 429 ? "rate limited, try again later" : (await response.text()).slice(0, 300);
        throw new Error(`Exa returned ${response.status}: ${reason}`);
      }
      return text(mcpText(await response.text()) ?? `No results found for: ${params.query}`);
    },
  });

  pi.registerTool({
    name: "load_skill",
    label: "Load skill",
    description: "Load a skill's instructions (SKILL.md) or one of its reference files",
    promptSnippet: "Load a skill listed under available_skills",
    parameters: Type.Object({
      name: Type.String({ description: "Skill name from available_skills" }),
      file: Type.Optional(Type.String({ description: "File inside the skill, e.g. references/aave.md (default: SKILL.md)" })),
    }),
    async execute(_toolCallId, params) {
      const dir = skillDir(params.name);
      if (!dir) return text(`no skill named ${params.name}`);
      const file = params.file?.trim() || "SKILL.md";
      const root = realpathSync(dir);
      const target = join(root, file);
      const resolved = existsSync(target) ? realpathSync(target) : undefined;
      const inside = resolved !== undefined && relative(root, resolved).split(sep)[0] !== ".." && resolved !== root;
      if (!inside || ![".md", ".txt"].includes(extname(resolved)) || !statSync(resolved).isFile()) {
        return text(`no file ${file} in skill ${params.name}. files: ${skillFiles(root).join(", ")}`);
      }
      const content = truncate(readFileSync(resolved, "utf-8"), SKILL_FILE_MAX);
      const others = skillFiles(root).filter((f) => f !== relative(root, resolved).split(sep).join("/"));
      return text(others.length ? `${content}\n\n[other files in this skill: ${others.join(", ")}]` : content);
    },
  });

  pi.registerTool({
    name: "remember",
    label: "Remember",
    description: "Save a durable fact about the server to memory",
    promptSnippet: "Save a durable fact about someone or something in this server",
    promptGuidelines: ["Use remember for facts worth recalling later, not chatter."],
    parameters: Type.Object({
      fact: Type.String({ description: "The fact to remember", maxLength: 500 }),
      about_user_id: Type.Optional(Type.String({ description: "Discord user id the fact is about" })),
    }),
    async execute(_toolCallId, params) {
      const about = params.about_user_id?.trim() ?? "";
      const result = db
        .prepare("INSERT INTO memories (guild_id, author_id, content, created_at) VALUES (?, ?, ?, ?)")
        .run(guildId, /^\d+$/.test(about) ? BigInt(about) : null, params.fact, Math.floor(Date.now() / 1000));
      return text(`saved memory #${result.lastInsertRowid}`);
    },
  });

  pi.registerTool({
    name: "forget",
    label: "Forget",
    description: "Delete a saved memory by id",
    promptSnippet: "Delete a saved memory by id",
    parameters: Type.Object({
      id: Type.Number({ description: "Memory id" }),
    }),
    async execute(_toolCallId, params) {
      const result = db.prepare("DELETE FROM memories WHERE id = ? AND guild_id = ?").run(params.id, guildId);
      if (result.changes === 0) return text(`no memory #${params.id}`);
      return text(`forgot memory #${params.id}`);
    },
  });

  pi.registerTool({
    name: "recall_memory",
    label: "Recall memory",
    description: "Search saved facts by keyword",
    promptSnippet: "Search saved facts about this server",
    parameters: Type.Object({
      query: Type.String({ description: "Keywords to search for" }),
      limit: Type.Optional(Type.Number({ minimum: 1, maximum: 20, default: 8 })),
    }),
    async execute(_toolCallId, params) {
      const limit = params.limit ?? 8;
      let rows: MemoryRow[];
      try {
        const match = ftsQuery(params.query);
        if (!match) throw new Error("empty query");
        rows = db
          .prepare(
            `SELECT m.id, m.content, m.created_at FROM memories_fts f
             JOIN memories m ON m.id = f.rowid
             WHERE memories_fts MATCH ? AND m.guild_id = ?
             ORDER BY m.id DESC LIMIT ?`,
          )
          .all(match, guildId, limit) as MemoryRow[];
      } catch {
        rows = db
          .prepare(
            `SELECT id, content, created_at FROM memories
             WHERE guild_id = ? AND content LIKE ? ESCAPE '\\'
             ORDER BY id DESC LIMIT ?`,
          )
          .all(guildId, likePattern(params.query), limit) as MemoryRow[];
      }
      if (rows.length === 0) return text(`no memories found for: ${params.query}`);
      const out = rows.map((r) => `#${r.id} (${dateOnly(r.created_at)}): ${r.content}`).join("\n");
      return text(truncate(out, 4000));
    },
  });

  pi.registerTool({
    name: "search_messages",
    label: "Search messages",
    description: "Search past channel messages in this server",
    promptSnippet: "Search past messages in this server by keyword",
    parameters: Type.Object({
      query: Type.String({ description: "Keywords to search for" }),
      limit: Type.Optional(Type.Number({ minimum: 1, maximum: 30, default: 15 })),
      channel: Type.Optional(Type.String({ description: "Channel name to limit the search to" })),
    }),
    async execute(_toolCallId, params) {
      const limit = params.limit ?? 15;
      const channel = params.channel?.replace(/^#/, "");
      let rows: MessageRow[];
      try {
        const match = ftsQuery(params.query);
        if (!match) throw new Error("empty query");
        const base = `SELECT m.channel_name, m.author_name, m.content, m.created_at
                      FROM messages_fts f JOIN messages m ON m.id = f.rowid
                      WHERE messages_fts MATCH ? AND m.guild_id = ?`;
        rows = (
          channel
            ? db.prepare(`${base} AND m.channel_name = ? ORDER BY m.id DESC LIMIT ?`).all(match, guildId, channel, limit)
            : db.prepare(`${base} ORDER BY m.id DESC LIMIT ?`).all(match, guildId, limit)
        ) as MessageRow[];
      } catch {
        const base = `SELECT channel_name, author_name, content, created_at FROM messages
                      WHERE guild_id = ? AND content LIKE ? ESCAPE '\\'`;
        rows = (
          channel
            ? db.prepare(`${base} AND channel_name = ? ORDER BY id DESC LIMIT ?`).all(guildId, likePattern(params.query), channel, limit)
            : db.prepare(`${base} ORDER BY id DESC LIMIT ?`).all(guildId, likePattern(params.query), limit)
        ) as MessageRow[];
      }
      if (rows.length === 0) return text(`no messages found for: ${params.query}`);
      const out = rows
        .map((r) => {
          const content = r.content.length > 400 ? `${r.content.slice(0, 397)}...` : r.content;
          return `[${dateTime(r.created_at)}] #${r.channel_name} ${r.author_name}: ${content}`;
        })
        .join("\n");
      return text(truncate(out, 6000));
    },
  });
}
