import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, test } from "@playwright/test";

/**
 * Screenshots of every destination at four viewport sizes, plus an axe scan per page.
 * Needs at least one finished demo replay (the spec finds the newest one through the API).
 * Output: apps/web/screenshots/<size>/<page>.png (gitignored).
 */
const SIZES = [
  { name: "1440x900", width: 1440, height: 900 },
  { name: "1280x800", width: 1280, height: 800 },
  { name: "768x1024", width: 768, height: 1024 },
  { name: "390x844", width: 390, height: 844 },
];

interface Ctx {
  /** a project with at least one recovery evaluation, if any (shows the populated recovery page) */
  evaluatedProjectId: number | null;
  projectId: number;
  incidentId: number | null;
  firstSignal: string | null;
}

async function discover(page: Page): Promise<Ctx> {
  const runs = (await (await page.request.get("/api/v1/runs")).json()) as { status: string; project_id: number | null; scenario: string }[];
  const run = runs.find((r) => r.status === "finished" && r.project_id && r.scenario === "unit_fault") ?? runs.find((r) => r.project_id);
  test.skip(!run, "no demo replay exists: start one in the lab first");
  const projectId = run!.project_id!;
  const incs = (await (await page.request.get(`/api/v1/projects/${projectId}/incidents`)).json()) as { id: number; first_seen: string }[];
  const first = incs.sort((a, b) => a.first_seen.localeCompare(b.first_seen))[0];
  let evaluatedProjectId: number | null = null;
  for (const p of (await (await page.request.get("/api/v1/projects")).json()) as { id: number }[]) {
    const evs = (await (await page.request.get(`/api/v1/projects/${p.id}/evaluations`)).json()) as unknown[];
    if (evs.length) {
      evaluatedProjectId = p.id;
      break;
    }
  }
  return { projectId, evaluatedProjectId, incidentId: first?.id ?? null, firstSignal: first?.first_seen ?? null };
}

function pages(c: Ctx): [string, string][] {
  const out: [string, string][] = [
    ["home", "/"],
    ["overview", `/projects/${c.projectId}`],
    ["incidents", `/projects/${c.projectId}/incidents`],
    ["drift", `/projects/${c.projectId}/drift`],
    ["models", `/projects/${c.projectId}/models`],
    ["recovery", `/projects/${c.projectId}/recovery`],
    ["lab", "/lab"],
    ["benchmarks", "/benchmarks"],
    ["settings", "/settings"],
  ];
  if (c.evaluatedProjectId) out.push(["recovery-evaluated", `/projects/${c.evaluatedProjectId}/recovery`]);
  if (c.incidentId) {
    out.push(["incident-replay", `/incidents/${c.incidentId}`]);
    // historical cursor: shortly after the first signal (sparse / immature-outcome state)
    if (c.firstSignal) out.push(["overview-at-first-signal", `/projects/${c.projectId}?as_of=${encodeURIComponent(c.firstSignal)}`]);
  }
  return out;
}

/**
 * The app scrolls inside <main> (fixed rail and header), so Playwright's fullPage sees only the viewport.
 * Grow the viewport by main's overflow for the capture, then restore it.
 */
async function fullShot(page: Page, path: string) {
  const vp = page.viewportSize()!;
  const extra = await page.evaluate(() => {
    const m = document.getElementById("main");
    return m ? Math.max(0, m.scrollHeight - m.clientHeight) : 0;
  });
  if (extra > 0) {
    await page.setViewportSize({ width: vp.width, height: vp.height + extra });
    await page.waitForTimeout(400); // charts resize
  }
  await page.screenshot({ path });
  if (extra > 0) await page.setViewportSize(vp);
}

async function settle(page: Page) {
  await page.waitForLoadState("networkidle");
  await expect(page.locator('[aria-busy="true"]')).toHaveCount(0);
  await page.waitForTimeout(400); // charts render on the next frame
}

for (const size of SIZES) {
  test(`screens ${size.name}`, async ({ page }) => {
    test.setTimeout(180_000); // ~14 pages, two captures each
    await page.setViewportSize({ width: size.width, height: size.height });
    const c = await discover(page);
    for (const [name, path] of pages(c)) {
      await page.goto(path);
      await settle(page);
      await expect(page.locator("h1").first()).toBeVisible();
      await page.screenshot({ path: `screenshots/${size.name}/${name}.png` }); // exactly what fits on screen
      await fullShot(page, `screenshots/${size.name}/${name}-full.png`);
    }
  });
}

test("light theme overview", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const c = await discover(page);
  await page.addInitScript(() => localStorage.setItem("sentinel.theme", "light"));
  await page.goto(`/projects/${c.projectId}`);
  await settle(page);
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
  await fullShot(page, "screenshots/1440x900/overview-light-full.png");
});

test("axe: no serious or critical violations", async ({ page }) => {
  test.setTimeout(180_000); // axe over every page
  await page.setViewportSize({ width: 1440, height: 900 });
  const c = await discover(page);
  const report: string[] = [];
  for (const [name, path] of pages(c)) {
    await page.goto(path);
    await settle(page);
    const r = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze();
    for (const v of r.violations.filter((v) => v.impact === "serious" || v.impact === "critical")) {
      report.push(`${name}: ${v.id} (${v.impact}) ×${v.nodes.length} — ${v.nodes[0]?.target.join(" ")}`);
    }
  }
  expect(report, report.join("\n")).toEqual([]);
});

test("keyboard: skip link, command menu, incident row", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const c = await discover(page);
  await page.goto(`/projects/${c.projectId}`);
  await settle(page);
  await page.keyboard.press("Tab");
  await expect(page.getByRole("link", { name: /skip to content/i })).toBeFocused();
  await page.keyboard.press("Control+k");
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  if (c.incidentId) {
    const row = page.locator("tbody tr[tabindex='0']").first();
    await row.focus();
    await page.keyboard.press("Enter");
    await expect(page.getByRole("dialog")).toBeVisible();
    await expect(page).toHaveURL(/incident=/);
  }
});
