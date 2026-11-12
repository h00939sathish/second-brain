from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    b = p.chromium.launch()
    pg = b.new_context(viewport={'width': 1440, 'height': 900}).new_page()
    pg.goto('http://localhost:3000', wait_until='domcontentloaded')
    pg.wait_for_timeout(2000)
    pg.locator('nav[aria-label="Primary views"] button', has_text='Workflow Orchestrator').click()
    pg.wait_for_timeout(1500)
    print('stage cards:', pg.locator('main h3').count())
    print('conn lines:', pg.evaluate("document.querySelectorAll('main .h-3\\\\.5.w-0\\\\.5').length"))
    print('any bg gold dot:', pg.evaluate("[...document.querySelectorAll('main .rounded-full')].filter(e=>e.className.includes('bg-[#C9A86A]')).length"))
    print('title:', pg.evaluate("document.querySelector('main h1') && document.querySelector('main h1').textContent"))
    b.close()
