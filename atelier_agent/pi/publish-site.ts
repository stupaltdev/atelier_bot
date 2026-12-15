import { publishWebsites, validateSiteName } from "./site-publisher.ts";

const workspaceRoot = (process.env.ATELIER_SITE_DIR ?? "").trim();
if (!workspaceRoot) {
  console.error("ATELIER_SITE_DIR is not set");
  process.exit(1);
}

const rawSite = process.argv[2]?.trim();

try {
  const siteName = rawSite ? validateSiteName(rawSite) : undefined;
  const result = await publishWebsites(
    workspaceRoot,
    {
      accountId: (process.env.CLOUDFLARE_ACCOUNT_ID ?? "").trim(),
      apiToken: (process.env.CLOUDFLARE_API_TOKEN ?? "").trim(),
      projectName: (process.env.ATELIER_PAGES_PROJECT ?? "").trim(),
      customDomain: (process.env.ATELIER_PAGES_DOMAIN ?? "").trim() || undefined,
    },
    siteName,
  );
  process.stdout.write(JSON.stringify(result) + "\n");
} catch (error) {
  console.error(error instanceof Error ? error.message : String(error));
  process.exit(1);
}
