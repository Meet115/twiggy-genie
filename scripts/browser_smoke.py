"""Optional actual Chromium smoke. Run against a local disposable server.
Install: pip install playwright; playwright install chromium (or set CHROMIUM_PATH).
"""
import os, sys
from playwright.sync_api import sync_playwright, expect
base=sys.argv[1].rstrip('/') if len(sys.argv)>1 else 'http://127.0.0.1:8000'
with sync_playwright() as p:
    args={'headless':True, 'args':['--no-sandbox']}
    if os.getenv('CHROMIUM_PATH'): args['executable_path']=os.environ['CHROMIUM_PATH']
    browser=p.chromium.launch(**args)
    page=browser.new_page(viewport={'width':1440,'height':900},accept_downloads=True)
    errors=[];page.on('pageerror',lambda err:errors.append(str(err)))
    page.goto(base);page.get_by_role('button',name='Instant Demo',exact=False).click()
    expect(page.locator('#authModal')).to_be_hidden()
    def send(text):
        with page.expect_response(lambda r:'/api/chat/stream' in r.url and r.status==200):
            page.locator('#chatInput').fill(text);page.locator('#chatInput').press('Enter')
        page.wait_for_function('SENDING === false')
    send('compare something spicy under 300 within 30 minutes')
    expect(page.get_by_text('Decision Board — choose, then review')).to_be_visible()
    expect(page.locator('#cartContent')).to_contain_text('empty')
    page.get_by_role('button',name='Choose & preview').first.click()
    page.wait_for_function('SENDING === false')
    expect(page.locator('#cartContent')).to_contain_text('Confirm order')
    assert not page.request.get(base+'/api/orders',headers={'Authorization':'Bearer '+page.evaluate('TOKEN')}).json()['orders']
    send('clear cart')
    print('PASS browser Decision Board read-only comparison and explicit preview selection')
    send('order something spicy under 1 that arrives in 30 minutes, no peanuts')
    expect(page.locator('#cartContent')).to_contain_text('empty')
    expect(page.get_by_text('Meal Compass • 0 matches',exact=False)).to_be_visible()
    page.get_by_text('Meal Compass • 0 matches',exact=False).click()
    page.get_by_role('button',name='Use budget',exact=False).click()
    page.wait_for_function('SENDING === false')
    expect(page.locator('#cartContent')).to_contain_text('Confirm order')
    token=page.evaluate('TOKEN')
    assert not page.request.get(base+'/api/orders',headers={'Authorization':'Bearer '+token}).json()['orders']
    print('PASS browser login, streamed tool trace, zero-match panel and explicit budget relaxation; no premature order')
    page.get_by_role('button',name='Confirm order',exact=True).click()
    page.wait_for_function('SENDING === false')
    expect(page.locator('#orderCard')).to_be_visible(timeout=10000)
    page.locator('#passportPanel summary').click()
    expect(page.locator('#passportContent')).to_contain_text('Signature verified by Twiggy')
    with page.expect_download() as download:
        page.locator('#passportDownload').click()
    assert download.value.suggested_filename.endswith('-safety-passport.json')
    page.locator('#passportFile').set_input_files(str(download.value.path()))
    expect(page.locator('#passportVerifyStatus')).to_contain_text('Verified:')
    expect(page.locator('#cartContent')).to_contain_text('empty')
    print('PASS browser consent, live tracking, verified receipt and actual JSON download')
    if os.getenv('BROWSER_SCREENSHOT'): page.screenshot(path=os.environ['BROWSER_SCREENSHOT'],full_page=True)
    page.set_viewport_size({'width':390,'height':844})
    expect(page.locator('#chatInput')).to_be_visible()
    assert not errors, errors
    print('PASS mobile viewport chat visible; no uncaught JavaScript errors')
    browser.close()
