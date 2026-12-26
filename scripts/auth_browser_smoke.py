"""Run against a disposable Twiggy server; requires Playwright and Chromium."""
import os, sys, uuid
from playwright.sync_api import sync_playwright, expect
base=sys.argv[1].rstrip('/') if len(sys.argv)>1 else 'http://127.0.0.1:8000'
with sync_playwright() as p:
    opts={'headless':True,'args':['--no-sandbox']}
    if os.getenv('CHROMIUM_PATH'): opts['executable_path']=os.environ['CHROMIUM_PATH']
    browser=p.chromium.launch(**opts)
    page=browser.new_page(viewport={'width':1440,'height':900});errors=[]
    page.on('pageerror',lambda e:errors.append(str(e)))
    page.goto(base);expect(page.locator('#authTitle')).to_have_text('Welcome back.')
    if os.getenv('AUTH_SCREENSHOT_DIR'): page.screenshot(path=os.path.join(os.environ['AUTH_SCREENSHOT_DIR'],'Twiggy_Sign_In.png'),animations='disabled')
    page.get_by_role('button',name='Quick lunch',exact=False).click();expect(page.locator('#demoQuery')).to_contain_text('25 minutes')
    email='ui-'+uuid.uuid4().hex+'@example.com';password='Test-Only-Pass123!'
    page.locator('#authEmail').fill(email);page.locator('#authPass').fill('bad-password');page.locator('#authSubmitBtn').click();expect(page.locator('#authErr')).to_contain_text('Invalid email or password')
    page.locator('#signupTab').click();page.locator('#authName').fill('Riya Test');page.locator('#authPass').fill(password)
    page.locator('#passwordToggle').click();expect(page.locator('#authPass')).to_have_attribute('type','text');page.locator('#passwordToggle').click()
    page.locator('#authSubmitBtn').click();expect(page.locator('#authStep')).to_contain_text('Step 2');page.locator('#authCity').select_option('Pune');page.locator('#authDiet').select_option('jain');page.get_by_role('button',name='Peanuts',exact=True).click();page.locator('#authBudget').fill('450');page.locator('#authAddress').fill('Test address')
    if os.getenv('AUTH_SCREENSHOT_DIR'): page.screenshot(path=os.path.join(os.environ['AUTH_SCREENSHOT_DIR'],'Twiggy_Sign_Up.png'),animations='disabled')
    page.locator('#authSubmitBtn').click();expect(page.locator('#authModal')).to_be_hidden();expect(page.locator('#accountName')).to_have_text('Riya Test');expect(page.locator('#profileBadge')).to_contain_text('JAIN')
    token=page.evaluate('TOKEN');headers={'Authorization':'Bearer '+token};me=page.request.get(base+'/api/auth/me',headers=headers).json()['user'];assert me['budget']==450 and me['allergens']==['peanut'] and me['city']=='Pune' and me['address']=='Test address'
    print('PASS interactive example, failed login, password toggle, two-step signup, preferences saved')
    page.reload();expect(page.locator('#authModal')).to_be_hidden();expect(page.locator('#accountName')).to_have_text('Riya Test')
    second=page.request.post(base+'/api/auth/login',data={'email':email,'password':password}).json()['token']
    page.locator('#accountButton').click();expect(page.locator('#logoutModal')).to_be_visible();page.locator('#stayBtn').click();expect(page.locator('#logoutModal')).to_be_hidden();page.locator('#accountButton').click()
    if os.getenv('AUTH_SCREENSHOT_DIR'): page.screenshot(path=os.path.join(os.environ['AUTH_SCREENSHOT_DIR'],'Twiggy_Sign_Out.png'),animations='disabled')
    page.locator('#logoutBtn').click();expect(page.locator('#signedOutNotice')).to_contain_text('Signed out.');assert page.evaluate("localStorage.getItem('twiggy_token')") is None
    assert page.request.get(base+'/api/auth/me',headers=headers).status==401
    assert page.request.post(base+'/mcp',headers=headers,data={'jsonrpc':'2.0','id':1,'method':'tools/list'}).status==401
    assert page.request.get(base+'/api/auth/me',headers={'Authorization':'Bearer '+second}).status==200
    print('PASS persistent login, cancel logout, signout, REST and MCP token revocation, separate session intact')
    page.locator('#authEmail').fill(email);page.locator('#authPass').fill(password);page.locator('#authSubmitBtn').click();expect(page.locator('#authModal')).to_be_hidden();expect(page.locator('#accountName')).to_have_text('Riya Test')
    page.locator('#accountButton').click();page.locator('#logoutBtn').click();expect(page.locator('#signedOutNotice')).to_be_visible()
    page.set_viewport_size({'width':390,'height':844});expect(page.locator('#authSubmitBtn')).to_be_visible();assert page.evaluate('document.getElementById("authModal").scrollWidth <= innerWidth')
    if os.getenv('AUTH_SCREENSHOT_DIR'): page.screenshot(path=os.path.join(os.environ['AUTH_SCREENSHOT_DIR'],'Twiggy_Mobile.png'),animations='disabled')
    page.locator('#demoBtn').click();expect(page.locator('#authModal')).to_be_hidden();expect(page.locator('#accountName')).to_have_text('Demo account');assert not errors,errors
    print('PASS returning account, mobile sign-in and instant demo; no uncaught JavaScript errors')
    browser.close()
