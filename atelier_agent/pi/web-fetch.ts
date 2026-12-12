import { lookup as dnsLookup } from "node:dns/promises";
import http from "node:http";
import https from "node:https";
import net from "node:net";
import type { Readable } from "node:stream";
import zlib from "node:zlib";

export const DEFAULT_MAX_CHARS = 12_000;
export const MIN_MAX_CHARS = 500;
export const MAX_MAX_CHARS = 30_000;
export const DEFAULT_TIMEOUT_MS = 20_000;
export const MAX_REDIRECTS = 5;
export const MAX_RAW_BYTES = 2 * 1024 * 1024;
export const MAX_DECOMPRESSED_BYTES = 2 * 1024 * 1024;

const USER_AGENT =
  "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36";

const REDIRECT_STATUSES = new Set([301, 302, 303, 307, 308]);

const BLOCKED_HOSTNAME_SUFFIXES = [".localhost", ".local", ".internal", ".localdomain"];
const BLOCKED_HOSTNAMES = new Set(["localhost", "ip6-localhost", "ip6-loopback"]);

const NAMED_ENTITIES: Record<string, string> = {
  amp: "&",
  lt: "<",
  gt: ">",
  quot: '"',
  apos: "'",
  nbsp: " ",
  ensp: " ",
  emsp: " ",
  thinsp: " ",
  ndash: "-",
  mdash: "--",
  lsquo: "'",
  rsquo: "'",
  ldquo: '"',
  rdquo: '"',
  laquo: "<<",
  raquo: ">>",
  hellip: "...",
  bull: "*",
  middot: ".",
  copy: "(c)",
  reg: "(R)",
  trade: "(TM)",
  times: "x",
  divide: "/",
  minus: "-",
  plusmn: "+/-",
  deg: " deg",
  euro: "EUR",
  pound: "GBP",
  yen: "JPY",
  cent: "cent",
  rarr: "->",
  larr: "<-",
  uarr: "^",
  darr: "v",
  harr: "<->",
  frac12: "1/2",
  frac14: "1/4",
  frac34: "3/4",
};

// Windows-1252 C1 control byte mappings (128..159) used by legacy HTML numeric entities like &#151;.
const CP1252_C1: Record<number, number> = {
  128: 0x20ac,
  130: 0x201a,
  131: 0x0192,
  132: 0x201e,
  133: 0x2026,
  134: 0x2020,
  135: 0x2021,
  136: 0x02c6,
  137: 0x2030,
  138: 0x0160,
  139: 0x2039,
  140: 0x0152,
  142: 0x017d,
  145: 0x2018,
  146: 0x2019,
  147: 0x201c,
  148: 0x201d,
  149: 0x2022,
  150: 0x2013,
  151: 0x2014,
  152: 0x02dc,
  153: 0x2122,
  154: 0x0161,
  155: 0x203a,
  156: 0x0153,
  158: 0x017e,
  159: 0x0178,
};

export interface FetchOptions {
  maxChars?: number;
  timeoutMs?: number;
  maxRawBytes?: number;
  maxDecompressedBytes?: number;
  signal?: AbortSignal;
  allowPrivate?: boolean;
}

export interface FetchResult {
  url: string;
  status: number;
  contentType: string;
  title: string;
  content: string;
  truncated: boolean;
  totalChars: number;
  formatted: string;
}

export function isBlockedHostname(hostname: string): boolean {
  const host = hostname.replace(/^\[|\]$/g, "").replace(/\.+$/, "").toLowerCase();
  if (!host) return true;
  if (BLOCKED_HOSTNAMES.has(host)) return true;
  return BLOCKED_HOSTNAME_SUFFIXES.some((suffix) => host.endsWith(suffix));
}

function parseIpv4Octets(ip: string): [number, number, number, number] | null {
  const parts = ip.split(".");
  if (parts.length !== 4) return null;
  const nums: number[] = [];
  for (const part of parts) {
    if (!/^\d{1,3}$/.test(part)) return null;
    const n = Number(part);
    if (n < 0 || n > 255) return null;
    nums.push(n);
  }
  return [nums[0], nums[1], nums[2], nums[3]];
}

function isBlockedIpv4Octets(a: number, b: number, c: number, _d: number): boolean {
  if (a === 0) return true; // 0.0.0.0/8
  if (a === 10) return true; // 10.0.0.0/8
  if (a === 100 && b >= 64 && b <= 127) return true; // 100.64.0.0/10 (CGNAT)
  if (a === 127) return true; // 127.0.0.0/8 (loopback)
  if (a === 169 && b === 254) return true; // 169.254.0.0/16 (link-local / metadata)
  if (a === 172 && b >= 16 && b <= 31) return true; // 172.16.0.0/12
  if (a === 192 && b === 0 && c === 0) return true; // 192.0.0.0/24
  if (a === 192 && b === 0 && c === 2) return true; // 192.0.2.0/24 (TEST-NET-1)
  if (a === 192 && b === 168) return true; // 192.168.0.0/16
  if (a === 198 && (b === 18 || b === 19)) return true; // 198.18.0.0/15 (benchmarking)
  if (a === 198 && b === 51 && c === 100) return true; // 198.51.100.0/24 (TEST-NET-2)
  if (a === 203 && b === 0 && c === 113) return true; // 203.0.113.0/24 (TEST-NET-3)
  if (a >= 224) return true; // 224.0.0.0/4 multicast + 240.0.0.0/4 reserved/broadcast
  return false;
}

function parseIpv6Groups(ip: string): number[] | null {
  let raw = ip.toLowerCase();
  if (raw.includes("%")) return null;

  // Handle embedded IPv4 in the tail (e.g. ::ffff:127.0.0.1)
  const lastColon = raw.lastIndexOf(":");
  if (lastColon !== -1 && raw.slice(lastColon + 1).includes(".")) {
    const v4 = parseIpv4Octets(raw.slice(lastColon + 1));
    if (!v4) return null;
    const hi = ((v4[0] << 8) | v4[1]).toString(16);
    const lo = ((v4[2] << 8) | v4[3]).toString(16);
    raw = `${raw.slice(0, lastColon)}:${hi}:${lo}`;
  }

  const halves = raw.split("::");
  if (halves.length > 2) return null;
  const left = halves[0] ? halves[0].split(":") : [];
  const right = halves.length === 2 && halves[1] ? halves[1].split(":") : [];

  const totalExplicit = left.length + right.length;
  if (halves.length === 1 && totalExplicit !== 8) return null;
  if (halves.length === 2 && totalExplicit >= 8) return null;

  const missing = halves.length === 2 ? 8 - totalExplicit : 0;
  const allParts = [...left, ...Array<string>(missing).fill("0"), ...right];
  if (allParts.length !== 8) return null;

  const groups: number[] = [];
  for (const part of allParts) {
    if (!/^[0-9a-f]{1,4}$/.test(part)) return null;
    groups.push(Number.parseInt(part, 16));
  }
  return groups;
}

export function isBlockedIp(ip: string): boolean {
  const bare = ip.trim().replace(/^\[|\]$/g, "");
  if (!bare || bare.includes("%")) return true;

  const family = net.isIP(bare);
  if (family === 4) {
    const octets = parseIpv4Octets(bare);
    return !octets || isBlockedIpv4Octets(...octets);
  }
  if (family === 6) {
    const g = parseIpv6Groups(bare);
    if (!g) return true;

    const allZeroHead5 = g[0] === 0 && g[1] === 0 && g[2] === 0 && g[3] === 0 && g[4] === 0;
    // :: and ::1
    if (allZeroHead5 && g[5] === 0 && g[6] === 0 && (g[7] === 0 || g[7] === 1)) return true;
    // ::ffff:0:0/96 (IPv4-mapped) and ::/96 (IPv4-compatible)
    if (allZeroHead5 && (g[5] === 0xffff || g[5] === 0)) {
      return isBlockedIpv4Octets((g[6] >> 8) & 0xff, g[6] & 0xff, (g[7] >> 8) & 0xff, g[7] & 0xff);
    }
    // ::ffff:0:0:0/96 (RFC 2765 IPv4-translated)
    if (g[0] === 0 && g[1] === 0 && g[2] === 0 && g[3] === 0 && g[4] === 0xffff && g[5] === 0) {
      return isBlockedIpv4Octets((g[6] >> 8) & 0xff, g[6] & 0xff, (g[7] >> 8) & 0xff, g[7] & 0xff);
    }
    // 64:ff9b::/96 and 64:ff9b:1::/48 (NAT64)
    if (g[0] === 0x0064 && g[1] === 0xff9b && (g[2] === 0x0001 || (g[2] === 0 && g[3] === 0 && g[4] === 0 && g[5] === 0))) {
      return true;
    }
    // 100::/64 (discard)
    if (g[0] === 0x0100 && g[1] === 0 && g[2] === 0 && g[3] === 0) return true;
    // 2001::/32 (Teredo) and 2001:db8::/32 (documentation)
    if (g[0] === 0x2001 && (g[1] === 0x0000 || g[1] === 0x0db8)) return true;
    // 2002::/16 (6to4 embedding IPv4 in groups 1 and 2)
    if (g[0] === 0x2002) {
      return isBlockedIpv4Octets((g[1] >> 8) & 0xff, g[1] & 0xff, (g[2] >> 8) & 0xff, g[2] & 0xff);
    }
    // fc00::/7 (unique local)
    if ((g[0] & 0xfe00) === 0xfc00) return true;
    // fe80::/10 (link-local) and fec0::/10 (deprecated site-local)
    if ((g[0] & 0xffc0) === 0xfe80 || (g[0] & 0xffc0) === 0xfec0) return true;
    // ff00::/8 (multicast)
    if ((g[0] & 0xff00) === 0xff00) return true;
    return false;
  }

  return true;
}

export function validatePublicUrl(rawUrl: string, allowPrivate = false): URL {
  let parsed: URL;
  try {
    parsed = new URL(rawUrl.trim());
  } catch {
    throw new Error(`Invalid URL: ${rawUrl}`);
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    throw new Error(`Unsupported URL scheme "${parsed.protocol}" (only http and https are allowed)`);
  }
  if (parsed.username || parsed.password) {
    throw new Error("URLs with embedded credentials are not allowed");
  }
  if (!allowPrivate) {
    if (isBlockedHostname(parsed.hostname)) {
      throw new Error(`Blocked request to non-public hostname: ${parsed.hostname}`);
    }
    const bare = parsed.hostname.replace(/^\[|\]$/g, "");
    if (net.isIP(bare) !== 0 && isBlockedIp(bare)) {
      throw new Error(`Blocked request to non-public IP address: ${bare}`);
    }
  }
  return parsed;
}

export function decodeHtmlEntities(input: string): string {
  return input.replace(/&(#x[0-9a-fA-F]+|#\d+|[a-zA-Z][a-zA-Z0-9]+);/g, (full, entity: string) => {
    if (entity.startsWith("#x") || entity.startsWith("#X")) {
      const code = Number.parseInt(entity.slice(2), 16);
      return codePointToString(code) ?? full;
    }
    if (entity.startsWith("#")) {
      const code = Number.parseInt(entity.slice(1), 10);
      const mapped = CP1252_C1[code] ?? code;
      return codePointToString(mapped) ?? full;
    }
    return NAMED_ENTITIES[entity] ?? NAMED_ENTITIES[entity.toLowerCase()] ?? full;
  });
}

function codePointToString(code: number): string | null {
  if (!Number.isInteger(code) || code <= 0 || code > 0x10ffff) return null;
  if (code >= 0xd800 && code <= 0xdfff) return null;
  return String.fromCodePoint(code);
}

function extractAttr(attrs: string, name: string): string | undefined {
  const re = new RegExp(`(?:^|\\s)${name}\\s*=\\s*(?:"([^"]*)"|'([^']*)'|([^\\s"'=<>` + "`" + `]+))`, "i");
  const match = attrs.match(re);
  if (!match) return undefined;
  return match[1] ?? match[2] ?? match[3];
}

function resolveLinkUrl(href: string, baseUrl: string): string | null {
  const cleaned = decodeHtmlEntities(href).trim();
  if (!cleaned || cleaned.startsWith("#")) return null;
  if (/^(?:javascript|data|vbscript):/i.test(cleaned)) return null;
  try {
    const resolved = new URL(cleaned, baseUrl);
    if (resolved.protocol !== "http:" && resolved.protocol !== "https:") return null;
    return resolved.toString();
  } catch {
    return null;
  }
}

function extractMetaContent(html: string, attrName: string, attrValue: string): string {
  const re = new RegExp(`<meta\\b([^>]*\\b${attrName}\\s*=\\s*["']?${attrValue}["']?[^>]*)>`, "i");
  const match = html.match(re);
  if (!match) return "";
  const content = extractAttr(match[1], "content");
  return content ? decodeHtmlEntities(content).replace(/\s+/g, " ").trim() : "";
}

function stripTagsAndEntities(fragment: string): string {
  return decodeHtmlEntities(fragment.replace(/<[^>]+>/g, "")).replace(/\s+/g, " ").trim();
}

function convertHtmlBody(bodyHtml: string, baseUrl: string): string {
  const preBlocks: string[] = [];
  const inlineBlocks: string[] = [];
  const stashPre = (value: string) => {
    const token = `\uE000PRE_${preBlocks.length}\uE001`;
    preBlocks.push(value);
    return token;
  };
  const stashInline = (value: string) => {
    const token = `\uE000INL_${inlineBlocks.length}\uE001`;
    inlineBlocks.push(value);
    return token;
  };
  const restoreInline = (value: string) =>
    value.replace(/\uE000INL_(\d+)\uE001/g, (_full, idx: string) => inlineBlocks[Number(idx)] ?? "");

  // Strip any stray private-use sentinel characters from input so they cannot collide with placeholders.
  let work = bodyHtml.replace(/[\uE000\uE001]/g, "");

  // Preserve <pre> code blocks before whitespace collapsing and tag stripping.
  work = work.replace(/<pre\b([^>]*)>([\s\S]*?)<\/pre>/gi, (_full, preAttrs: string, inner: string) => {
    const codeMatch = inner.match(/<code\b([^>]*)>([\s\S]*?)<\/code>/i);
    const attrs = `${preAttrs} ${codeMatch?.[1] ?? ""}`;
    const langMatch = attrs.match(/\b(?:language|lang)-([a-z0-9_+-]+)/i);
    const lang = langMatch ? langMatch[1].toLowerCase() : "";
    const rawCode = (codeMatch ? codeMatch[2] : inner)
      .replace(/<br\s*\/?>/gi, "\n")
      .replace(/<[^>]+>/g, "");
    const decoded = decodeHtmlEntities(rawCode).replace(/\r\n?/g, "\n").replace(/^\n+|\n+$/g, "");
    return stashPre(decoded ? `\n\n\`\`\`${lang}\n${decoded}\n\`\`\`\n\n` : "");
  });

  // Inline <code> (stashed so decoded `<tag>` literals are never stripped or double-decoded)
  work = work.replace(/<code\b[^>]*>([\s\S]*?)<\/code>/gi, (_full, inner: string) => {
    const code = stripTagsAndEntities(inner);
    if (!code) return "";
    const fence = code.includes("`") ? "``" : "`";
    return stashInline(`${fence}${code}${fence}`);
  });

  // Images with meaningful alt text
  work = work.replace(/<img\b([^>]*)>/gi, (_full, attrs: string) => {
    const alt = extractAttr(attrs, "alt");
    const cleaned = alt ? decodeHtmlEntities(alt).replace(/\s+/g, " ").trim() : "";
    return cleaned ? stashInline(`[image: ${cleaned}]`) : "";
  });

  // Anchor links (before headings so <a><h1>Title</h1></a> and <h1><a>Title</a></h1> both stay clean)
  work = work.replace(/<a\b([^>]*)>([\s\S]*?)<\/a>/gi, (_full, attrs: string, inner: string) => {
    const label = restoreInline(stripTagsAndEntities(inner)).replace(/\s+/g, " ").trim();
    if (!label) return "";
    const href = extractAttr(attrs, "href");
    if (!href) return stashInline(label);
    const resolved = resolveLinkUrl(href, baseUrl);
    if (!resolved || label === resolved) return stashInline(label);
    return stashInline(`[${label}](${resolved})`);
  });

  // Headings h1..h6
  work = work.replace(/<h([1-6])\b[^>]*>([\s\S]*?)<\/h\1>/gi, (_full, level: string, inner: string) => {
    const heading = restoreInline(stripTagsAndEntities(inner)).replace(/\s+/g, " ").trim();
    return heading ? `\n\n${stashInline(`${"#".repeat(Number(level))} ${heading}`)}\n\n` : "\n\n";
  });

  // Line breaks, horizontal rules, lists, tables, block boundaries
  work = work
    .replace(/<br\s*\/?>/gi, "\n")
    .replace(/<hr\b[^>]*\/?>/gi, "\n\n---\n\n")
    .replace(/<li\b[^>]*>/gi, "\n- ")
    .replace(/<\/li>/gi, "\n")
    .replace(/<tr\b[^>]*>/gi, "\n")
    .replace(/<\/tr>/gi, "\n")
    .replace(/<\/t[dh]>/gi, " | ")
    .replace(/<blockquote\b[^>]*>/gi, "\n\n> ")
    .replace(/<\/blockquote>/gi, "\n\n")
    .replace(/<\/?(?:p|section|article|main|header|footer|aside|figure|figcaption|ul|ol|dl|dt|dd|table|thead|tbody|tfoot)\b[^>]*>/gi, "\n\n")
    .replace(/<\/?div\b[^>]*>/gi, "\n");

  // Remove remaining tags and decode entities once on remaining body text
  work = decodeHtmlEntities(work.replace(/<[^>]+>/g, ""));

  // Restore inline placeholders before whitespace cleanup (already entity-decoded), then clean whitespace
  work = restoreInline(work)
    .replace(/\r\n?/g, "\n")
    .replace(/[ \t\f\v]+/g, " ")
    .replace(/[ \t]*\n[ \t]*/g, "\n")
    .replace(/ *\| *\n/g, "\n")
    .replace(/\n{3,}/g, "\n\n")
    .trim();

  // Restore <pre> code blocks untouched
  work = work.replace(/\uE000PRE_(\d+)\uE001/g, (_full, idx: string) => preBlocks[Number(idx)] ?? "");
  return work.replace(/\n{3,}/g, "\n\n").trim();
}

export function htmlToMarkdown(
  html: string,
  baseUrl: string,
): { title: string; description: string; text: string } {
  const titleMatch = html.match(/<title\b[^>]*>([\s\S]*?)<\/title>/i);
  const title =
    (titleMatch ? decodeHtmlEntities(titleMatch[1]).replace(/\s+/g, " ").trim() : "") ||
    extractMetaContent(html, "property", "og:title") ||
    extractMetaContent(html, "name", "twitter:title");

  const description =
    extractMetaContent(html, "name", "description") ||
    extractMetaContent(html, "property", "og:description");

  let cleaned = html
    .replace(/<!--[\s\S]*?-->/g, "")
    .replace(/<head\b[^>]*>[\s\S]*?(?:<\/head>|$)/gi, "")
    .replace(/<(script|style|noscript|template|svg|canvas|iframe|object)\b[^>]*>[\s\S]*?(?:<\/\1>|$)/gi, "");

  const withoutNav = cleaned.replace(/<nav\b[^>]*>[\s\S]*?<\/nav>/gi, "");
  let text = convertHtmlBody(withoutNav, baseUrl);
  if (text.length < 100 && withoutNav !== cleaned) {
    const withNav = convertHtmlBody(cleaned, baseUrl);
    if (withNav.length > text.length) {
      text = withNav;
    }
  }

  return { title, description, text };
}

function parseContentType(header: string | undefined): { mimeType: string; charset: string } {
  if (!header) return { mimeType: "", charset: "utf-8" };
  const parts = header.split(";").map((p) => p.trim());
  const mimeType = (parts[0] ?? "").toLowerCase();
  let charset = "utf-8";
  for (const part of parts.slice(1)) {
    const match = part.match(/^charset\s*=\s*["']?([^"'\s;]+)["']?$/i);
    if (match) {
      charset = match[1].toLowerCase();
      break;
    }
  }
  return { mimeType, charset };
}

function isTextMimeType(mimeType: string): boolean {
  if (!mimeType) return true;
  if (mimeType.startsWith("text/")) return true;
  if (mimeType.endsWith("+json") || mimeType.endsWith("+xml")) return true;
  return new Set([
    "application/json",
    "application/xml",
    "application/xhtml+xml",
    "application/javascript",
    "application/x-javascript",
    "application/yaml",
    "application/x-yaml",
    "application/toml",
  ]).has(mimeType);
}

function decodeBytes(buffer: Buffer, charset: string): string {
  try {
    return new TextDecoder(charset, { fatal: false }).decode(buffer);
  } catch {
    return new TextDecoder("utf-8", { fatal: false }).decode(buffer);
  }
}

function createDecompressors(encoding: string | undefined): Readable[] {
  const encodings = (encoding ?? "")
    .split(",")
    .map((e) => e.trim().toLowerCase())
    .filter((e) => e && e !== "identity");
  if (encodings.length === 0) return [];
  // Content-Encoding lists encodings in the order applied, so decode in reverse order.
  return encodings.reverse().map((enc) => {
    if (enc === "gzip" || enc === "x-gzip") return zlib.createGunzip();
    if (enc === "deflate") return zlib.createInflate();
    if (enc === "br") return zlib.createBrotliDecompress();
    if (enc === "zstd" && typeof zlib.createZstdDecompress === "function") {
      return zlib.createZstdDecompress();
    }
    throw new Error(`Unsupported Content-Encoding: ${enc}`);
  });
}

interface HttpHopResponse {
  statusCode: number;
  statusMessage: string;
  headers: http.IncomingHttpHeaders;
  body: Buffer;
  byteCapped: boolean;
}

function createSafeLookup(): NonNullable<http.RequestOptions["lookup"]> {
  return (hostname, options, callback) => {
    const family = typeof options === "object" && options?.family ? options.family : 0;
    const hints = typeof options === "object" && options?.hints ? options.hints : undefined;
    const all = typeof options === "object" && Boolean(options?.all);

    dnsLookup(hostname, { all: true, family: family === 4 || family === 6 ? family : 0, hints, verbatim: true })
      .then((addresses) => {
        if (addresses.length === 0) {
          const err = new Error(`DNS lookup returned no addresses for ${hostname}`);
          if (all) {
            (callback as (err: Error, addresses: never[]) => void)(err, []);
          } else {
            (callback as (err: Error, address: string, family: number) => void)(err, "", 4);
          }
          return;
        }
        for (const entry of addresses) {
          if (isBlockedIp(entry.address)) {
            const err = new Error(`Blocked request to non-public IP address (${entry.address}) for ${hostname}`);
            if (all) {
              (callback as (err: Error, addresses: never[]) => void)(err, []);
            } else {
              (callback as (err: Error, address: string, family: number) => void)(err, "", 4);
            }
            return;
          }
        }
        if (all) {
          (callback as (err: null, addresses: typeof addresses) => void)(null, addresses);
        } else {
          (callback as (err: null, address: string, family: number) => void)(
            null,
            addresses[0].address,
            addresses[0].family,
          );
        }
      })
      .catch((err: Error) => {
        if (all) {
          (callback as (err: Error, addresses: never[]) => void)(err, []);
        } else {
          (callback as (err: Error, address: string, family: number) => void)(err, "", 4);
        }
      });
  };
}

function requestOnce(
  targetUrl: URL,
  opts: {
    allowPrivate: boolean;
    maxRawBytes: number;
    maxDecompressedBytes: number;
    signal: AbortSignal;
    timeoutErrorFactory: () => Error;
  },
): Promise<HttpHopResponse> {
  return new Promise((resolve, reject) => {
    if (opts.signal.aborted) {
      reject(opts.timeoutErrorFactory());
      return;
    }

    const transport = targetUrl.protocol === "https:" ? https : http;
    const reqOptions: https.RequestOptions = {
      method: "GET",
      headers: {
        "user-agent": USER_AGENT,
        accept: "text/html,application/xhtml+xml,application/xml;q=0.9,text/plain;q=0.8,application/json;q=0.8,*/*;q=0.5",
        "accept-language": "en-US,en;q=0.9",
        "accept-encoding": "gzip, deflate, br",
      },
      signal: opts.signal,
      ...(opts.allowPrivate ? {} : { lookup: createSafeLookup() }),
    };

    let settled = false;
    let activeRes: http.IncomingMessage | null = null;
    let activeDecompressors: Readable[] = [];
    let req: http.ClientRequest;

    const cleanupStreams = () => {
      activeRes?.destroy();
      for (const stream of activeDecompressors) {
        stream.destroy();
      }
      req?.destroy();
    };

    const onAbort = () => {
      cleanupStreams();
      finish(() => reject(opts.timeoutErrorFactory()));
    };

    const finish = (fn: () => void) => {
      if (settled) return;
      settled = true;
      opts.signal.removeEventListener("abort", onAbort);
      fn();
    };

    opts.signal.addEventListener("abort", onAbort, { once: true });

    req = transport.request(targetUrl, reqOptions, (res) => {
      activeRes = res;
      const statusCode = res.statusCode ?? 0;
      const statusMessage = res.statusMessage ?? "";

      if (REDIRECT_STATUSES.has(statusCode)) {
        res.resume();
        finish(() =>
          resolve({ statusCode, statusMessage, headers: res.headers, body: Buffer.alloc(0), byteCapped: false }),
        );
        return;
      }

      if (statusCode < 200 || statusCode >= 300) {
        res.resume();
        finish(() =>
          reject(
            new Error(`HTTP ${statusCode}${statusMessage ? ` ${statusMessage}` : ""} fetching ${targetUrl.toString()}`),
          ),
        );
        return;
      }

      const { mimeType } = parseContentType(res.headers["content-type"]);
      if (!isTextMimeType(mimeType)) {
        cleanupStreams();
        finish(() =>
          reject(new Error(`Cannot read non-text content (${mimeType}) from ${targetUrl.toString()}`)),
        );
        return;
      }

      try {
        activeDecompressors = createDecompressors(res.headers["content-encoding"]);
      } catch (err) {
        cleanupStreams();
        finish(() => reject(err instanceof Error ? err : new Error(String(err))));
        return;
      }

      const chunks: Buffer[] = [];
      let rawBytes = 0;
      let decompressedBytes = 0;
      let capped = false;
      let ended = false;

      const capAndResolve = () => {
        if (capped) return;
        capped = true;
        cleanupStreams();
        finish(() =>
          resolve({ statusCode, statusMessage, headers: res.headers, body: Buffer.concat(chunks), byteCapped: true }),
        );
      };

      const hasDecompressor = activeDecompressors.length > 0;
      let reader: Readable = res;
      for (const stream of activeDecompressors) {
        reader = reader.pipe(stream as NodeJS.ReadWriteStream) as Readable;
      }

      if (hasDecompressor) {
        res.on("data", (chunk: Buffer) => {
          rawBytes += chunk.length;
          if (rawBytes > opts.maxRawBytes) {
            capAndResolve();
          }
        });
      }

      const maxOutputBytes = hasDecompressor
        ? opts.maxDecompressedBytes
        : Math.min(opts.maxRawBytes, opts.maxDecompressedBytes);

      reader.on("data", (chunk: Buffer) => {
        if (capped) return;
        const remaining = maxOutputBytes - decompressedBytes;
        if (remaining <= 0) {
          capAndResolve();
          return;
        }
        if (chunk.length > remaining) {
          chunks.push(chunk.subarray(0, remaining));
          decompressedBytes += remaining;
          capAndResolve();
          return;
        }
        chunks.push(chunk);
        decompressedBytes += chunk.length;
      });

      reader.on("end", () => {
        ended = true;
        finish(() =>
          resolve({ statusCode, statusMessage, headers: res.headers, body: Buffer.concat(chunks), byteCapped: false }),
        );
      });

      reader.on("close", () => {
        if (ended || capped) return;
        if (opts.signal.aborted) {
          finish(() => reject(opts.timeoutErrorFactory()));
          return;
        }
        finish(() => reject(new Error(`Connection closed prematurely fetching ${targetUrl.toString()}`)));
      });

      res.on("error", (err) => {
        if (capped) return;
        finish(() => reject(opts.signal.aborted ? opts.timeoutErrorFactory() : err));
      });

      for (const stream of activeDecompressors) {
        stream.on("error", (err) => {
          if (capped) return;
          finish(() => reject(opts.signal.aborted ? opts.timeoutErrorFactory() : err));
        });
      }
    });

    req.on("error", (err) => {
      if (opts.signal.aborted) {
        finish(() => reject(opts.timeoutErrorFactory()));
        return;
      }
      finish(() => reject(err));
    });

    req.end();
  });
}

function clampMaxChars(value: number | undefined): number {
  if (value === undefined || !Number.isFinite(value)) return DEFAULT_MAX_CHARS;
  return Math.max(MIN_MAX_CHARS, Math.min(MAX_MAX_CHARS, Math.floor(value)));
}

export async function fetchWebpage(rawUrl: string, options: FetchOptions = {}): Promise<FetchResult> {
  const maxChars = clampMaxChars(options.maxChars);
  const timeoutMs = options.timeoutMs ?? DEFAULT_TIMEOUT_MS;
  const maxRawBytes = options.maxRawBytes ?? MAX_RAW_BYTES;
  const maxDecompressedBytes = options.maxDecompressedBytes ?? MAX_DECOMPRESSED_BYTES;
  const allowPrivate = options.allowPrivate ?? false;

  if (options.signal?.aborted) {
    throw new Error("Request aborted");
  }

  const timeoutSignal = AbortSignal.timeout(timeoutMs);
  const combinedSignal = options.signal ? AbortSignal.any([options.signal, timeoutSignal]) : timeoutSignal;

  let currentUrl = validatePublicUrl(rawUrl, allowPrivate);
  const timeoutErrorFactory = () =>
    options.signal?.aborted
      ? new Error("Request aborted")
      : new Error(`Timed out after ${timeoutMs}ms fetching ${currentUrl.toString()}`);

  let response: HttpHopResponse | null = null;
  for (let hop = 0; hop <= MAX_REDIRECTS; hop++) {
    response = await requestOnce(currentUrl, {
      allowPrivate,
      maxRawBytes,
      maxDecompressedBytes,
      signal: combinedSignal,
      timeoutErrorFactory,
    });

    if (!REDIRECT_STATUSES.has(response.statusCode)) {
      break;
    }

    const location = response.headers.location;
    if (!location) {
      throw new Error(`Redirect (${response.statusCode}) with no Location header from ${currentUrl.toString()}`);
    }
    if (hop === MAX_REDIRECTS) {
      throw new Error(`Too many redirects (>${MAX_REDIRECTS}) fetching ${rawUrl}`);
    }

    const nextRaw = new URL(Array.isArray(location) ? location[0] : location, currentUrl).toString();
    currentUrl = validatePublicUrl(nextRaw, allowPrivate);
  }

  if (!response) {
    throw new Error(`Failed to fetch ${rawUrl}`);
  }

  const finalUrl = currentUrl.toString();
  const { mimeType: headerMime, charset } = parseContentType(response.headers["content-type"]);
  const decoded = decodeBytes(response.body, charset);

  const looksHtml =
    headerMime === "text/html" ||
    headerMime === "application/xhtml+xml" ||
    (!headerMime && /^\s*(?:<!doctype\s+html|<html\b)/i.test(decoded));

  const contentType = headerMime || (looksHtml ? "text/html" : "text/plain");

  let title = "";
  let extracted = "";

  if (looksHtml) {
    const parsed = htmlToMarkdown(decoded, finalUrl);
    title = parsed.title;
    extracted = parsed.text;
    if (parsed.description && extracted.length < 200) {
      extracted = extracted ? `${parsed.description}\n\n${extracted}` : parsed.description;
    }
  } else if (contentType === "application/json" || contentType.endsWith("+json")) {
    try {
      extracted = JSON.stringify(JSON.parse(decoded), null, 2);
    } catch {
      extracted = decoded.trim();
    }
  } else {
    extracted = decoded.trim();
  }

  const totalChars = extracted.length;
  const charTruncated = totalChars > maxChars;
  const truncated = charTruncated || response.byteCapped;
  const content = charTruncated ? extracted.slice(0, maxChars).trimEnd() : extracted;

  const headerLines = [];
  if (title) headerLines.push(`Title: ${title}`);
  headerLines.push(`URL: ${finalUrl}`);
  headerLines.push(`Content-Type: ${contentType}`);

  const bodySection = content || "(no readable text content on page)";
  const truncationNote = charTruncated
    ? `\n\n[truncated: showing first ${content.length} of ${totalChars} chars${response.byteCapped ? "; source response exceeded download limit" : ""}]`
    : response.byteCapped
      ? "\n\n[truncated: source response exceeded download limit]"
      : "";
  const formatted = `${headerLines.join("\n")}\n\n${bodySection}${truncationNote}`;

  return {
    url: finalUrl,
    status: response.statusCode,
    contentType,
    title,
    content,
    truncated,
    totalChars,
    formatted,
  };
}
