import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";

export interface ScreenshotRequest {
  html?: string;
  root_dir?: string;
  path?: string;
  width?: number;
  height?: number;
  full_page?: boolean;
  scale?: number;
  color_scheme?: "light" | "dark";
  background?: string;
}

export interface ScreenshotResult {
  mime_type: string;
  data_base64: string;
  width: number;
  height: number;
  viewport_width: number;
  viewport_height: number;
  full_page: boolean;
  cropped: boolean;
  bytes: number;
  content_height: number;
  overflow_x: boolean;
  overflow_elements: string[];
  collisions: [string, string][];
  landmarks: string[];
  measurement_error?: string;
}

const SCREENSHOT_SCRIPT = fileURLToPath(new URL("../screenshot.py", import.meta.url));
const RENDER_TIMEOUT_MS = 20_000;
const MAX_STDOUT_BYTES = 16 * 1024 * 1024;
const MAX_STDERR_BYTES = 16 * 1024;

export async function renderScreenshot(
  request: ScreenshotRequest,
  signal?: AbortSignal,
): Promise<ScreenshotResult> {
  if (signal?.aborted) throw new Error("screenshot cancelled");
  const pythonBin = (process.env.ATELIER_PYTHON || "python3").trim() || "python3";

  return new Promise((resolve, reject) => {
    const proc = spawn(pythonBin, [SCREENSHOT_SCRIPT], {
      stdio: ["pipe", "pipe", "pipe"],
      env: process.env,
    });
    const stdoutChunks: Buffer[] = [];
    const stderrChunks: Buffer[] = [];
    let stdoutBytes = 0;
    let stderrBytes = 0;
    let settled = false;

    const finish = (fn: () => void) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      signal?.removeEventListener("abort", onAbort);
      fn();
    };

    const killProc = () => {
      try {
        proc.kill("SIGKILL");
      } catch {
        // already exited
      }
    };

    const onAbort = () => {
      killProc();
      finish(() => reject(new Error("screenshot cancelled")));
    };
    signal?.addEventListener("abort", onAbort, { once: true });

    const timer = setTimeout(() => {
      killProc();
      finish(() => reject(new Error("screenshot rendering timed out")));
    }, RENDER_TIMEOUT_MS);

    proc.stdout.on("data", (chunk: Buffer) => {
      stdoutBytes += chunk.byteLength;
      if (stdoutBytes > MAX_STDOUT_BYTES) {
        killProc();
        finish(() => reject(new Error("screenshot output exceeded size limit")));
        return;
      }
      stdoutChunks.push(chunk);
    });

    proc.stderr.on("data", (chunk: Buffer) => {
      if (stderrBytes < MAX_STDERR_BYTES) {
        stderrChunks.push(chunk.subarray(0, MAX_STDERR_BYTES - stderrBytes));
        stderrBytes += chunk.byteLength;
      }
    });

    proc.on("error", (err) => {
      finish(() => reject(new Error(`failed to start screenshot renderer: ${err.message}`)));
    });

    proc.on("close", (code) => {
      const stderr = Buffer.concat(stderrChunks).toString("utf8").trim();
      if (code !== 0) {
        finish(() => reject(new Error(stderr || `screenshot renderer exited with code ${code}`)));
        return;
      }
      try {
        const parsed = JSON.parse(Buffer.concat(stdoutChunks).toString("utf8")) as ScreenshotResult;
        if (!parsed.data_base64 || !parsed.mime_type) {
          throw new Error("screenshot renderer returned incomplete image data");
        }
        finish(() => resolve(parsed));
      } catch (err) {
        const msg = err instanceof Error ? err.message : String(err);
        finish(() => reject(new Error(`invalid screenshot renderer output: ${msg}`)));
      }
    });

    proc.stdin.on("error", () => {
      // process exited early; handled by close
    });
    proc.stdin.end(JSON.stringify(request));
  });
}

export function formatScreenshotSummary(result: ScreenshotResult, extraNote?: string): string {
  const kib = (result.bytes / 1024).toFixed(1);
  const mode = result.full_page ? (result.cropped ? "full_page, cropped at max height" : "full_page") : `viewport ${result.viewport_width}x${result.viewport_height}`;
  const lines = [
    `rendered ${result.width}x${result.height} PNG (${mode}, content_height=${result.content_height}px, ${kib} KiB)`,
    result.overflow_x
      ? `overflow_x: possible (${result.overflow_elements.join("; ")}); check the screenshot, clipped or scrolling containers also list here`
      : "overflow_x: none",
    result.collisions.length > 0
      ? `collisions (${result.collisions.length}): ${result.collisions.map(([a, b]) => `${a} <> ${b}`).join("; ")}`
      : "collisions: none",
  ];
  if (result.landmarks.length > 0) {
    lines.push(`landmarks: ${result.landmarks.join(" | ")}`);
  }
  if (result.measurement_error) {
    lines.push(`measurement note: ${result.measurement_error}`);
  }
  if (extraNote) {
    lines.push(extraNote);
  }
  return lines.join("\n");
}

export function buildScreenshotToolResult(
  result: ScreenshotResult,
  opts?: { modelSupportsImages?: boolean; extraNote?: string },
) {
  const supportsImages = opts?.modelSupportsImages ?? true;
  const noteParts = [opts?.extraNote];
  if (!supportsImages) {
    noteParts.push("[Current model does not support images; only layout measurements are shown.]");
  }
  const summary = formatScreenshotSummary(result, noteParts.filter(Boolean).join("\n") || undefined);
  if (!supportsImages) {
    return { content: [{ type: "text" as const, text: summary }], details: {} };
  }
  return {
    content: [
      { type: "text" as const, text: summary },
      { type: "image" as const, data: result.data_base64, mimeType: result.mime_type },
    ],
    details: {},
  };
}
