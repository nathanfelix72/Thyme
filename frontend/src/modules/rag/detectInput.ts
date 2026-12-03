// What did the person give "Add recipes"? Plain logic, no React, so it can be tested with plain Node.
//
// These are the SAME rules as backend/app/modules/recipes/input_detect.py, which is what actually
// routes the import. This copy only drives the live "Detected: ..." line. Both are tested against
// ONE shared table (backend/tests/fixtures/input_detection.json), so they cannot drift apart.

export type DetectionKind = "empty" | "links" | "json" | "text";
export type Override = "" | "web" | "drive" | "text";

export type Detection = {
  kind: DetectionKind;
  web: string[];
  drive: string[];
  social: string[];
};

export const SOCIAL_HOSTS = ["instagram.com", "tiktok.com", "youtube.com", "youtu.be", "facebook.com", "fb.com", "fb.watch", "pinterest.com", "pin.it"];
export const DRIVE_HOSTS = ["drive.google.com", "docs.google.com"];
export const MAX_URLS = 25;

export const SOCIAL_MESSAGE =
  "links from Instagram, TikTok, YouTube, Facebook and Pinterest can't be imported yet. Try the recipe's own website instead";

// "allrecipes.com/recipe/123": one token, a dotted domain ending in letters, then a path.
// "e.g.", "1.5 cups" and "1.5/2" are NOT links.
const BARE_DOMAIN = /^(?:[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?\.)+[A-Za-z]{2,}(?::\d+)?\/\S*$/;

function hostnameOf(url: string): string {
  try {
    return new URL(url).hostname.toLowerCase();
  } catch {
    return "";
  }
}

/** The https URL a line stands for, or null if the line isn't a link. */
export function normalizeUrl(line: string): string | null {
  const token = line.trim();
  if (!token || /\s/.test(token)) return null;
  const lower = token.toLowerCase();
  if (lower.startsWith("http://") || lower.startsWith("https://")) return hostnameOf(token) ? token : null;
  if (lower.startsWith("www.")) {
    const candidate = "https://" + token;
    return hostnameOf(candidate) && token.slice(4).includes(".") ? candidate : null;
  }
  if (BARE_DOMAIN.test(token)) return "https://" + token;
  return null;
}

function hostMatches(url: string, hosts: string[]): boolean {
  const host = hostnameOf(url);
  return hosts.some((h) => host === h || host.endsWith("." + h));
}

export function classifyUrl(url: string): "drive" | "social" | "web" {
  if (hostMatches(url, DRIVE_HOSTS)) return "drive";
  if (hostMatches(url, SOCIAL_HOSTS)) return "social";
  return "web";
}

export function looksLikeJson(text: string): boolean {
  const stripped = text.trim();
  if (!stripped || !"{[".includes(stripped[0])) return false;
  try {
    JSON.parse(stripped);
    return true;
  } catch {
    return false;
  }
}

/** Classify the text box. `override` is the person's correction ("Not right? Change"). */
export function classifyInput(text: string, override: Override = ""): Detection {
  const none = { web: [], drive: [], social: [] };
  const lines = (text || "").split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
  if (!lines.length) return { kind: "empty", ...none };
  if (override === "text") return { kind: "text", ...none };
  if (override === "web" || override === "drive") {
    const urls = lines
      .map((l) => normalizeUrl(l) ?? (/\s/.test(l) ? null : "https://" + l))
      .filter((u): u is string => Boolean(u));
    if (!urls.length) return { kind: "text", ...none };
    return override === "web" ? { kind: "links", web: urls, drive: [], social: [] } : { kind: "links", web: [], drive: urls, social: [] };
  }
  const urls = lines.map(normalizeUrl);
  if (urls.every(Boolean)) {
    const found: Detection = { kind: "links", web: [], drive: [], social: [] };
    for (const url of urls as string[]) found[classifyUrl(url)].push(url);
    return found;
  }
  if (looksLikeJson(text)) return { kind: "json", ...none };
  return { kind: "text", ...none };
}

// ---- files -----------------------------------------------------------------

const DOC_EXTS = [".pdf", ".docx", ".xlsx", ".csv", ".txt", ".md", ".json"];
const IMAGE_EXTS = [".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"];
export const ACCEPT = [".zip", ...DOC_EXTS, ...IMAGE_EXTS].join(",");

export type FileSummary = { files: number; zips: number; photos: number; unsupported: string[] };

export function summarizeFiles(files: { name: string }[]): FileSummary {
  const out: FileSummary = { files: 0, zips: 0, photos: 0, unsupported: [] };
  for (const f of files) {
    const dot = f.name.lastIndexOf(".");
    const ext = dot >= 0 ? f.name.slice(dot).toLowerCase() : "";
    if (ext === ".zip") out.zips++;
    else if (IMAGE_EXTS.includes(ext)) out.photos++;
    else if (DOC_EXTS.includes(ext)) out.files++;
    else out.unsupported.push(ext || f.name);
  }
  return out;
}

const plural = (n: number, one: string, many = one + "s") => `${n} ${n === 1 ? one : many}`;

/** What was detected, as separate short phrases: ["3 files, 1 zip", "recipe website", ...]. */
export function describeParts(files: { name: string }[], detection: Detection): string[] {
  const parts: string[] = [];
  const f = summarizeFiles(files);
  const fileParts = [
    f.files ? plural(f.files, "file") : "",
    f.zips ? plural(f.zips, "zip") : "",
    f.photos ? plural(f.photos, "photo") : "",
    f.unsupported.length ? `${f.unsupported.length} not supported` : "",
  ].filter(Boolean);
  if (fileParts.length) parts.push(fileParts.join(", "));

  if (detection.kind === "links") {
    if (detection.web.length) parts.push(detection.web.length === 1 ? "recipe website" : `${detection.web.length} recipe websites`);
    if (detection.drive.length) {
      const folders = detection.drive.filter((u) => /\/folders\//.test(u)).length;
      parts.push(
        detection.drive.length === 1
          ? folders ? "Google Drive folder" : "Google Drive link"
          : `${detection.drive.length} Google Drive links`,
      );
    }
    if (detection.social.length) parts.push(plural(detection.social.length, "social link") + " (can't import yet)");
  } else if (detection.kind === "json") {
    parts.push("pasted JSON recipe");
  } else if (detection.kind === "text") {
    parts.push("pasted recipe text");
  }
  return parts;
}

/** "Detected: 3 files, 1 zip" / "Detected: Google Drive folder" / ... or null when there is nothing yet. */
export function describeInput(files: { name: string }[], detection: Detection): string | null {
  const parts = describeParts(files, detection);
  return parts.length ? `Detected: ${parts.join(" + ")}` : null;
}
