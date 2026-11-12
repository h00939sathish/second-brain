# P3 verification for t-20261111-bdf7c0: the first-poll null window must show
# "Loading cards…", never "No cards in X", before any data was observed.
# READ-ONLY against the real vault: all checks go through the vite dev proxy;
# offline-variant checks use Playwright route interception, nothing is written.
import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

OUT = Path(__file__).parent
BASE = "http://localhost:3000"
report = {"checks": [], "screenshots": []}


def check(name: str, ok: bool, detail: str = ""):
    report["checks"].append({"name": name, "ok": bool(ok), "detail": detail})
    print(("PASS " if ok else "FAIL ") + name + ((" :: " + detail) if detail else ""))


def shot(page, name: str):
    path = OUT / name
    page.screenshot(path=str(path), full_page=True)
    report["screenshots"].append(name)
    print("shot " + name)


def nav(page, label: str):
    page.locator('nav[aria-label="Primary views"] button', has_text=label).click()
    page.wait_for_timeout(400)


def counts(page):
    def n(testid):
        return page.locator(f'[data-testid="{testid}"]').count()
    return {
        "loading": n("kanban-data-loading"),
        "unavailable": n("kanban-data-unavailable"),
        "no_cards": n("kanban-no-cards"),
    }


with sync_playwright() as p:
    browser = p.chromium.launch()
    ctx = browser.new_context(viewport={"width": 1440, "height": 900})
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))

    # ---- State 1: null window, made deterministic without racing.
    # The handler returns None and never calls continue/fulfill/abort, so every
    # /api request stays PENDING exactly like a first poll that never answers.
    page.route("**/api/**", lambda route: None)
    page.goto(BASE, wait_until="domcontentloaded", timeout=60000)
    nav(page, "Kanban Board")
    loading = page.locator('[data-testid="kanban-data-loading"]')
    loading.first.wait_for(state="visible", timeout=20000)
    c = counts(page)
    check("pending: 5 x kanban-data-loading", c["loading"] == 5, str(c))
    check("pending: 0 x kanban-no-cards", c["no_cards"] == 0, str(c))
    check("pending: 0 x kanban-data-unavailable", c["unavailable"] == 0, str(c))
    shot(page, "01-first-poll-pending-loading.png")

    # ---- State 2: real data after the first poll resolves.
    page.unroute_all()
    page.reload(wait_until="domcontentloaded", timeout=60000)
    cards = page.locator('div[draggable="true"]')
    cards.first.wait_for(state="visible", timeout=30000)  # first /api/status poll ~6s here
    page.wait_for_timeout(500)
    c = counts(page)
    check("online: 0 x kanban-data-loading", c["loading"] == 0, str(c))
    check("online: cards > 0 on second-brain", cards.count() > 0, f"cards={cards.count()}")
    check("online: no console page errors", not errors, "; ".join(errors[:3]))
    shot(page, "02-online-with-cards.png")

    # ---- State 3: empty workspace via the TopAppBar select.
    select = page.locator('select[title="Scope every view to one workspace"]')
    page.wait_for_function(
        "document.querySelectorAll('select[title=\"Scope every view to one workspace\"] option').length > 1",
        timeout=30000,
    )
    select.select_option(label="global")
    empty = page.locator('[data-testid="kanban-no-cards"]')
    empty.first.wait_for(state="visible", timeout=30000)
    page.wait_for_timeout(1500)  # let any in-flight poll settle
    c = counts(page)
    check("empty-ws: 5 x kanban-no-cards", c["no_cards"] == 5, str(c))
    check("empty-ws: 0 x kanban-data-loading", c["loading"] == 0, str(c))
    check("empty-ws: 0 x kanban-data-unavailable", c["unavailable"] == 0, str(c))
    shot(page, "03-empty-workspace-no-cards.png")

    # ---- State 4: offline (first poll fails -> apiOnline === false).
    page.route("**/api/**", lambda route: route.abort())
    page.reload(wait_until="domcontentloaded", timeout=60000)
    nav(page, "Kanban Board")
    unavail = page.locator('[data-testid="kanban-data-unavailable"]')
    unavail.first.wait_for(state="visible", timeout=20000)
    c = counts(page)
    check("offline: 5 x kanban-data-unavailable", c["unavailable"] == 5, str(c))
    check("offline: 0 x kanban-data-loading", c["loading"] == 0, str(c))
    check("offline: 0 x kanban-no-cards", c["no_cards"] == 0, str(c))
    shot(page, "04-offline-unavailable.png")

    ctx.close()
    browser.close()

report["page_errors"] = errors
failed = [c for c in report["checks"] if not c["ok"]]
report["summary"] = f"{len(report['checks']) - len(failed)}/{len(report['checks'])} passed"
(OUT / "playwright-report.json").write_text(json.dumps(report, indent=2))
print("SUMMARY " + report["summary"])
sys.exit(1 if failed else 0)
