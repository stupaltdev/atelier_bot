export const MAX_FILES_PER_TURN = 10;
export const MAX_DISCORD_FILE_BYTES = 8 * 1024 * 1024;
const MAX_FILENAME_LENGTH = 128;

interface FileInput {
  filename: string;
  content?: string;
  encoding?: "utf8" | "base64";
  site?: string;
  path?: string;
}

export function validateFileInput(params: FileInput) {
  const { filename, content, encoding = "utf8", site, path } = params;
  if (
    !filename.trim() || filename === "." || filename === ".." ||
    filename.length > MAX_FILENAME_LENGTH || /[\/\\\p{Cc}]/u.test(filename)
  ) {
    throw new Error(`invalid filename: pass a plain filename up to ${MAX_FILENAME_LENGTH} characters`);
  }
  if (content !== undefined && site === undefined && path === undefined) {
    if (encoding !== "utf8" && encoding !== "base64") throw new Error("encoding must be utf8 or base64");
    return { filename, source: { content, encoding } };
  }
  if (content === undefined && params.encoding === undefined && site !== undefined && path !== undefined) {
    return { filename, source: { site, path } };
  }
  throw new Error("pass either content (with optional encoding) or site and path");
}

export function checkFileLimits(count: number, totalBytes: number, fileBytes: number): void {
  if (count >= MAX_FILES_PER_TURN) {
    throw new Error(`already queued ${MAX_FILES_PER_TURN} files this turn`);
  }
  if (fileBytes > MAX_DISCORD_FILE_BYTES) throw new Error("file exceeds the 8 MiB limit");
  if (totalBytes + fileBytes > MAX_DISCORD_FILE_BYTES) {
    throw new Error("files exceed the 8 MiB total limit per turn");
  }
}

export function decodeFileContent(content: string, encoding: "utf8" | "base64"): Buffer {
  if (encoding === "base64") {
    content = content.replace(/[\r\n]/g, "");
    const unpadded = content.replace(/=+$/, "");
    const padding = content.length - unpadded.length;
    if (
      !/^[A-Za-z0-9+/]*={0,2}$/.test(content) || unpadded.length % 4 === 1 ||
      (padding > 0 && content.length % 4 !== 0)
    ) {
      throw new Error("invalid base64 content");
    }
  }
  checkFileLimits(0, 0, Buffer.byteLength(content, encoding));
  return Buffer.from(content, encoding);
}
