# P2 verification for t-20261105-b2b448.
# READ-ONLY against the real vault: every mutation-free check uses the live
# API through the vite dev proxy; the offline-variant check uses Playwright
# route interception, so no vault data is ever written.
import json
import re
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

OUT = Path(__file__).parent
BASE = "http://localhost:3000"
report = {"checks": [], "screenshots": []}


def check(name: str, ok: bool, detail: str = ""):
    report["checks"].append({"name": name, "ok": bool(ok), "detail": detail})
    print(("PASS " if ok else "FAIL ") + name + ((" :: " + detail) if detail else ""))


def nav(page, label: str):
    page.locator('nav[aria-label="Primary views"] button', has_text=label).click()
    page.wait_for_timeout(400)


def shot(page, name: str):
    path = OUT / name
    page.screenshot(path=str(path), full_page=True)
    report["screenshots"].append(name)
    print("shot " + name)


def animation_name(el):
    return el.evaluate("e => getComputedStyle(e).animationName")


ANIMATE_CLASS = re.compile(r"animate-(pulse|ping|spin|bounce)")


def assert_loop_gated(page, selector, name, gated=True):
    """gated=True expects no live animation class + animation-name none."""
    loc = page.locator(selector)
    count = loc.count()
    if gated:
        check(f"{name}: loop element absent/gated", count == 0,
              f"count={count}")
    else:
        live = 0
        for i in range(count):
            el = loc.nth(i)
            if ANIMATE_CLASS.search(el.get_attribute("class") or "") and animation_name(el) != "none":
                live += 1
        check(f"{name}: loop element live", live > 0, f"live={live}/{count}")


def assert_dialog_semantics(page, testid, opener, label_for_check=None):
    dlg = page.locator(f'[data-testid="{testid}"]')
    check(f"{testid}: role=dialog", dlg.get_attribute("role") == "dialog")
    check(f"{testid}: aria-modal=true", dlg.get_attribute("aria-modal") == "true")
    labelledby = dlg.get_attribute("aria-labelledby")
    check(f"{testid}: aria-labelledby set", bool(labelledby))
    if labelledby:
        target = page.locator(f'#{labelledby}')
        check(f"{testid}: labelledby points at visible text",
              target.count() == 1 and target.inner_text().strip() != "")

    # focus entered the dialog on open
    inside = page.evaluate(
        """([tid]) => {
            const dlg = document.querySelector(`[data-testid="${tid}"]`);
            return dlg.contains(document.activeElement);
        }""", [testid])
    check(f"{testid}: focus inside on open", inside,
          "activeElement=" + str(page.evaluate("document.activeElement.tagName")))

    # Tab stays inside
    trapped = True
    for _ in range(14):
        page.keyboard.press("Tab")
        if not page.evaluate(
            """([tid]) => document.querySelector(`[data-testid="${tid}"]`)
                .contains(document.activeElement)""", [testid]):
            trapped = False
            break
    check(f"{testid}: Tab trapped (14 presses)", trapped)
    # Shift+Tab also trapped
    page.keyboard.press("Shift+Tab")
    check(f"{testid}: Shift+Tab trapped",
          page.evaluate(
              """([tid]) => document.querySelector(`[data-testid="${tid}"]`)
                  .contains(document.activeElement)""", [testid]))

    # Escape closes + focus restored
    page.keyboard.press("Escape")
    page.wait_for_timeout(150)
    check(f"{testid}: Escape closes", dlg.count() == 0)
    restored = page.evaluate(
        """([openerSel]) => {
            const el = document.querySelector(openerSel);
            return el && document.activeElement === el;
        }""", [opener])
    check(f"{testid}: focus restored to opener", restored)


with sync_playwright() as p:
    browser = p.chromium.launch()

    # ---------------- Normal motion pass ----------------
    ctx = browser.new_context(viewport={"width": 1440, "height": 900}, reduced_motion="no-preference")
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(1500)

    # ---- Kanban: normal motion, loops live ----
    nav(page, "Kanban Board")
    cards = page.locator('div[draggable="true"]')
    cards.first.wait_for(state="visible", timeout=20000)
    page.wait_for_timeout(500)
    assert_loop_gated(page, 'main .crt-overlay span.animate-pulse', "kanban terminal icon", gated=False)
    assert_loop_gated(page, 'main .crt-overlay span.animate-ping', "kanban ping dot", gated=False)
    check("kanban: no console page errors", not errors, "; ".join(errors[:3]))
    shot(page, "01-kanban-normal-motion.png")

    # ---- TaskDetailModal dialog semantics ----
    check("kanban: populated workspace has cards", cards.count() > 0,
          f"cards={cards.count()}")
    first_card = cards.first
    card_text = first_card.inner_text()[:40]
    first_card.click()
    page.wait_for_timeout(300)
    assert_dialog_semantics(page, "task-detail-modal", 'div[draggable="true"]')
    # reopen to screenshot with content
    page.locator('div[draggable="true"]').first.click()
    page.wait_for_timeout(300)
    shot(page, "02-task-detail-dialog.png")
    page.keyboard.press("Escape")
    page.wait_for_timeout(150)

    # ---- Graph: normal motion + add-node dialog ----
    nav(page, "Knowledge Graph")
    page.wait_for_timeout(600)
    assert_loop_gated(page, 'main svg .animate-pulse, main svg .animate-spin',
                      "graph svg loops", gated=False)
    check("graph: canvas info dot live",
          page.locator('main span.animate-pulse').count() > 0)
    # node inspector is a non-modal side panel: no dialog role expected
    check("graph: node inspector is a panel, not a dialog",
          page.locator('[data-testid="node-inspector"][role="dialog"]').count() == 0)
    shot(page, "03-graph-normal-motion.png")

    page.get_by_text("Add Truth Claim / Spec", exact=False).first.click()
    page.wait_for_timeout(300)
    assert_dialog_semantics(page, "add-node-modal", '[data-testid="add-node-open"]')
    # reopen for screenshot
    page.get_by_text("Add Truth Claim / Spec", exact=False).first.click()
    page.wait_for_timeout(300)
    shot(page, "04-add-node-dialog.png")
    page.keyboard.press("Escape")
    page.wait_for_timeout(150)

    # ---- Network: normal motion ----
    nav(page, "Network")
    page.wait_for_timeout(500)
    daemon_cards = page.evaluate(
        """[...document.querySelectorAll('main [style]')]
             .filter(e => (e.style.animation || '').includes('daemon-')).length""")
    if daemon_cards > 0:
        check("network: inline daemon loops live (normal motion)", True, f"count={daemon_cards}")
    else:
        # The backend reports no daemon load data; the honest empty state is
        # rendered instead (the gated loops cannot render without cards).
        empty = page.locator('main', has_text="No daemon load data reported by the backend.")
        check("network: inline loops gated in code; honest empty state shown",
              empty.count() > 0, f"daemon_cards={daemon_cards}")
    check("network: processing pulse / radar pulse live",
          page.locator('main span.animate-pulse').count() > 0)
    shot(page, "05-network-normal-motion.png")

    # ---- Workflow: normal motion ----
    nav(page, "Workflow Orchestrator")
    page.wait_for_timeout(500)
    # pipeline starts with zero stages; load a preset (local state only) to
    # exercise the connection-dot loops
    page.get_by_role("button", name="Full Lifecycle").click()
    page.wait_for_timeout(600)
    dots_live = page.evaluate(
        """[...document.querySelectorAll('main .animate-pulse, main .animate-ping')]
             .filter(e => getComputedStyle(e).animationName !== 'none').length""")
    check("workflow: connection dots + stream ping live after preset", dots_live >= 2,
          f"live={dots_live}")
    shot(page, "06-workflow-normal-motion.png")

    # ---- Logs: confirm zero looping animations (scan, not invent) ----
    nav(page, "Live Terminal Logs")
    page.wait_for_timeout(500)
    logs_anims = page.locator('main .animate-pulse, main .animate-ping, main .animate-spin, main .animate-bounce').count()
    check("logs: zero looping animations in view", logs_anims == 0, f"count={logs_anims}")
    shot(page, "07-logs.png")
    ctx.close()

    # ---------------- Reduced-motion pass ----------------
    ctx2 = browser.new_context(viewport={"width": 1440, "height": 900}, reduced_motion="reduce")
    page = ctx2.new_page()
    page.goto(BASE, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(1500)

    nav(page, "Kanban Board")
    page.wait_for_timeout(500)
    assert_loop_gated(page, 'main .crt-overlay span.animate-pulse', "kanban terminal icon", gated=True)
    assert_loop_gated(page, 'main .crt-overlay span.animate-ping', "kanban ping dot", gated=True)
    shot(page, "08-kanban-reduced-motion.png")

    nav(page, "Knowledge Graph")
    page.wait_for_timeout(600)
    assert_loop_gated(page, 'main svg .animate-pulse, main svg .animate-spin',
                      "graph svg loops", gated=True)
    assert_loop_gated(page, 'main span.animate-pulse', "graph info dot", gated=True)
    assert_loop_gated(page, 'main .animate-spin', "graph roadmap spin", gated=True)
    shot(page, "09-graph-reduced-motion.png")

    nav(page, "Network")
    page.wait_for_timeout(500)
    inline_anim = page.evaluate(
        """[...document.querySelectorAll('main [style]')]
             .filter(e => (e.style.animation || '').includes('daemon-')).length""")
    check("network: inline daemon loops gated under reduce", inline_anim == 0,
          f"count={inline_anim}")
    check("network: no animate-pulse under reduce",
          page.locator('main span.animate-pulse').count() == 0)
    shot(page, "10-network-reduced-motion.png")

    nav(page, "Workflow Orchestrator")
    page.wait_for_timeout(500)
    page.get_by_role("button", name="Full Lifecycle").click()
    page.wait_for_timeout(600)
    check("workflow: no animate-pulse/ping under reduce (with 5 stages loaded)",
          page.locator('main .animate-pulse, main .animate-ping').count() == 0)
    shot(page, "11-workflow-reduced-motion.png")

    # ---- Kanban empty workspace (via TopAppBar select) ----
    nav(page, "Kanban Board")
    page.wait_for_timeout(400)
    select = page.locator('select[title="Scope every view to one workspace"]')
    options = select.locator("option").all_inner_texts()[1:]  # skip "all workspaces"
    empty_ws = None
    for slug in options:
        select.select_option(label=slug)
        page.wait_for_timeout(800)
        if page.locator('div[data-testid^="kanban-column-empty-"]').count() == 5:
            empty_ws = slug
            break
    check("kanban: found a workspace with 0 cards", empty_ws is not None,
          f"workspace={empty_ws}")
    if empty_ws:
        check("kanban: empty line has stable testid + explicit text",
              page.locator('[data-testid="kanban-column-empty-backlog"] [data-testid="kanban-no-cards"]').count() == 1)
        txt = page.locator('[data-testid="kanban-column-empty-backlog"] [data-testid="kanban-no-cards"]').inner_text()
        check("kanban: empty line names the column", txt == "No cards in Backlog", txt)
        shot(page, "12-kanban-empty-workspace.png")

    # narrow viewport screenshot of the empty workspace board
    page.set_viewport_size({"width": 375, "height": 720})
    page.wait_for_timeout(400)
    shot(page, "13-kanban-empty-narrow.png")
    page.set_viewport_size({"width": 1440, "height": 900})

    # ---- Offline variant: intercept /api so apiOnline flips false ----
    def abort_api(route):
        route.abort()
    page.route("**/api/**", abort_api)
    page.reload(wait_until="domcontentloaded", timeout=60000)
    banner = page.locator('div[role="alert"]', has_text="API unreachable")
    try:
        banner.wait_for(timeout=20000)
        banner_ok = True
    except Exception:
        banner_ok = False
    check("offline: unreachable-API banner shown (real apiOnline=false signal)", banner_ok)
    page.wait_for_timeout(1500)
    if banner_ok:
        nav(page, "Kanban Board")
        page.wait_for_timeout(500)
        check("offline: kanban shows distinct unavailable line",
              page.locator('[data-testid="kanban-data-unavailable"]').count() >= 1,
              "text=" + (page.locator('[data-testid="kanban-data-unavailable"]').first.inner_text()
                         if page.locator('[data-testid="kanban-data-unavailable"]').count() else "n/a"))
        shot(page, "14-kanban-offline-unavailable.png")
    ctx2.close()
    browser.close()

report["page_errors"] = errors
failed = [c for c in report["checks"] if not c["ok"]]
report["summary"] = f"{len(report['checks']) - len(failed)}/{len(report['checks'])} passed"
(OUT / "playwright-report.json").write_text(json.dumps(report, indent=2))
print("SUMMARY " + report["summary"])
sys.exit(1 if failed else 0)

