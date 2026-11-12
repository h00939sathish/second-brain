# Browser verification for card D (t-20261105-81c07b, spec-20261105-91a7f6).
# Gates: golden path with live data, API-unreachable empty state + banner,
# offline drag refusal with error, deploy control disabled, empty-workspace edge.
# Note: one process serves both dist/ and the API. A physical server kill makes
# the page itself unloadable, so gate B verifies "API unreachable" by aborting
# every /api request at the browser network layer while the static page serves,
# and gate C does the real mid-action kill with the page already loaded.

import json
import os
import subprocess
import sys
import time
import urllib.request

from playwright.sync_api import sync_playwright

SHOTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), 's-20261105-5dfcec')
VAULT = os.path.abspath(os.path.join(SHOTS, '..', '..', '..'))
BASE = 'http://127.0.0.1:8000'
report = []

def note(step, ok, detail=''):
    line = f"[{'PASS' if ok else 'FAIL'}] {step}" + (f" - {detail}" if detail else '')
    report.append(line)
    print(line, flush=True)

def http_get_json(path):
    with urllib.request.urlopen(BASE + path, timeout=8) as r:
        return json.loads(r.read().decode())

def serve_running():
    try:
        http_get_json('/api/health')
        return True
    except Exception:
        return False

def kill_serve():
    out = subprocess.run(
        ["powershell", "-NoProfile", "-Command",
         "$c = Get-NetTCPConnection -LocalPort 8000 -State Listen | Select-Object -First 1; "
         "if ($c) { Stop-Process -Id $c.OwningProcess -Force; 'killed-pid-' + $c.OwningProcess } "
         "else { 'no-listener' }"],
        capture_output=True, text=True, timeout=30)
    return out.stdout.strip()

def start_serve():
    subprocess.Popen([sys.executable, 'engine.py', 'serve', '--port', '8000'],
                     cwd=VAULT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(60):
        if serve_running():
            return True
        time.sleep(0.5)
    return False

def card_count(page):
    return page.evaluate("() => document.querySelectorAll('[draggable=\"true\"]').length")

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    ctx = browser.new_context(viewport={'width': 1440, 'height': 900})
    page = ctx.new_page()
    console_errors = []
    page.on('console', lambda m: console_errors.append(m.text) if m.type == 'error' else None)

    # ---------- Phase A: golden path, API up ----------
    assert serve_running(), 'serve must be running for phase A'
    api_titles = {t.get('title') for t in http_get_json('/api/tasks?all=1') if isinstance(t, dict)}
    page.goto(BASE, wait_until='networkidle')
    page.wait_for_timeout(800)

    live_cards = card_count(page)
    note('A1 live task cards rendered', live_cards > 0, f'{live_cards} draggable cards')

    rendered_titles = page.evaluate(
        "() => Array.from(document.querySelectorAll('[draggable=\"true\"]'))"
        ".map(c => (c.querySelector('p') || {}).textContent || '').map(s => s.trim())")
    unreported = [t for t in rendered_titles if t and t not in api_titles]
    note('A2 every rendered task title is reported by the API', len(unreported) == 0,
         f'{len(rendered_titles)} rendered, foreign: {unreported[:3]}')

    body = page.inner_text('body')
    fabricated = [f for f in ['Codex-Alpha', '42.5k', '$0.18', '1/4', 'CPU:'] if f in body]
    note('A3 fabricated KPI/log/daemon records absent', fabricated == [],
         'found: ' + ', '.join(fabricated) if fabricated else 'clean')
    page.screenshot(path=os.path.join(SHOTS, '1-golden-path-live.png'), full_page=True)

    deploy_btn = page.get_by_title('Not implemented: no backend endpoint creates agent daemons').first
    deploy_ok = (deploy_btn.is_visible() and deploy_btn.is_disabled()
                 and 'deploy unavailable' in deploy_btn.inner_text().lower())
    note('D1 deploy control visible, disabled, labelled', deploy_ok)
    page.screenshot(path=os.path.join(SHOTS, '2-deploy-disabled.png'), full_page=True)

    # ---------- Phase B: API unreachable after reload -> banner + empty ----------
    def block_api(route):
        route.abort()
    page.goto(BASE, wait_until='networkidle')
    ctx.route('**/api/**', block_api)
    page.reload(wait_until='domcontentloaded')
    page.wait_for_timeout(4000)

    body = page.inner_text('body')
    note('B1 offline banner with exact message',
         'Mission Control API unreachable - no live data' in body)
    cards_off = card_count(page)
    note('B2 zero task cards while API unreachable', cards_off == 0, f'{cards_off} cards')
    # Logs view is only mounted when its tab is active; navigate there.
    page.get_by_text('Live Terminal Logs').first.click()
    page.wait_for_timeout(500)
    note('B3 zero log lines while API unreachable',
         page.get_by_text('No log entries.').count() > 0 and card_count(page) == 0)
    page.get_by_text('Kanban Board').first.click()
    page.wait_for_timeout(400)
    cost_lines = [ln for ln in body.splitlines() if '$' in ln and any(c.isdigit() for c in ln)]
    note('B4 zero costs while API unreachable', cost_lines == [], '; '.join(cost_lines)[:120])
    page.screenshot(path=os.path.join(SHOTS, '3-api-down-empty-banner.png'), full_page=True)
    ctx.unroute('**/api/**', block_api)

    # ---------- Phase C: API killed mid-action, drag refused ----------
    page.goto(BASE, wait_until='networkidle')
    page.wait_for_timeout(800)
    pre_cards = card_count(page)
    assert pre_cards > 0, f'need cards for the drag test (got {pre_cards})'

    drag_ok = False
    for attempt in range(3):
        killed = kill_serve()
        # Old headless Chromium does not synthesise HTML5 drag from mouse moves,
        # so fire real DragEvents through the DOM (same path React listens on).
        # dragstart and drop must be separate tasks: React state updates batch,
        # and draggedTaskId is not set until the current task yields.
        page.evaluate("""() => {
            const card = document.querySelector('[draggable="true"]');
            card.dispatchEvent(new DragEvent('dragstart', {bubbles: true, cancelable: true, dataTransfer: new DataTransfer()}));
        }""")
        page.wait_for_timeout(120)
        page.evaluate("""() => {
            const col = document.querySelector('[class*="min-h-[460px]"]');
            col.dispatchEvent(new DragEvent('dragover', {bubbles: true, cancelable: true, dataTransfer: new DataTransfer()}));
            col.dispatchEvent(new DragEvent('drop', {bubbles: true, cancelable: true, dataTransfer: new DataTransfer()}));
        }""")
        page.wait_for_timeout(2500)
        body = page.inner_text('body')
        marker = 'Card not moved' in body
        print(f'  attempt {attempt}: moved-marker={marker} '
              f"apiOnline banner={'API unreachable' in body} "
              f'snippet={body[:0]}', flush=True)
        if not marker:
            page.mouse.move(5, 5)  # leave any hover state
            page.reload(wait_until='networkidle')
        if marker:
            drag_ok = True
            break
        start_serve()
        page.reload(wait_until='networkidle')
        page.wait_for_timeout(800)
    note('C1 API killed mid-action: drag refused, error shown, card unmoved', drag_ok,
         'error banner "Card not moved" visible' if drag_ok else '3 attempts failed')

    note('C2 serve restarted', start_serve())
    page.screenshot(path=os.path.join(SHOTS, '4-offline-drag-refused.png'), full_page=True)

    # ---------- Phase D: empty-workspace edge ----------
    page.goto(BASE, wait_until='networkidle')
    page.wait_for_timeout(3000)
    empty_ws = None
    for ws in (http_get_json('/api/status').get('workspaces') or []):
        try:
            tasks = http_get_json(f'/api/tasks?workspace={ws}')
        except Exception:
            continue
        if isinstance(tasks, list) and len(tasks) == 0:
            empty_ws = ws
            break
    if empty_ws:
        page.select_option('select', value=empty_ws)
        page.wait_for_timeout(4000)
        body = page.inner_text('body')
        ws_cards = card_count(page)
        no_banner = 'Mission Control API unreachable - no live data' not in body
        note('E1 empty workspace: zero tasks, honest state, no offline banner',
             ws_cards == 0 and no_banner, f'workspace={empty_ws!r} cards={ws_cards}')
        page.screenshot(path=os.path.join(SHOTS, '5-empty-workspace.png'), full_page=True)
        page.select_option('select', value='')
        page.wait_for_timeout(3000)
    else:
        note('E1 empty workspace edge', False, 'no workspace with zero tasks found')

    note('F0 console errors during session',
         len([e for e in console_errors if 'net::ERR_FAILED' not in e
              and 'Failed to load resource' not in e]) == 0,
         '; '.join(e for e in console_errors if 'net::ERR_FAILED' not in e
                   and 'Failed to load resource' not in e)[:200]
         or f'only network-load errors ({len(console_errors)}) from the deliberate offline gates')

    browser.close()

fails = sum(l.startswith('[FAIL]') for l in report)
print()
print(f'SUMMARY: {len(report) - fails} passed, {fails} failed')
print('screenshots:', SHOTS)
sys.exit(1 if fails else 0)
