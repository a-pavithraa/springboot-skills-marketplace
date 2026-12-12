// Clicks through a rendered assessment page in a real browser: what the Python tests can't see.
// Run by hand, not in CI: node tests/assess-page/check-page.cjs <report.html or the URL serve.py printed>
// Needs Playwright (npm i -g playwright, or the copy @playwright/mcp brings) and Chrome or Edge installed.
const path = require('path');

function playwright() {
  for (const name of ['playwright', path.join(require('child_process').execSync('npm root -g').toString().trim(),
    '@playwright/mcp/node_modules/playwright')]) {
    try { return require(name); } catch (e) { /* try the next */ }
  }
  throw new Error('Playwright not found: npm i -g playwright');
}

(async () => {
  const target = process.argv[2];
  if (!target) { console.error('usage: check-page.cjs <report.html | served URL>'); process.exit(2); }
  const served = /^https?:/.test(target);
  const url = served ? target : 'file:///' + path.resolve(target).replace(/\\/g, '/');
  const { chromium } = playwright();
  let browser;
  for (const channel of ['chrome', 'msedge', undefined]) {
    try { browser = await chromium.launch(channel ? { channel } : {}); break; } catch (e) { /* next browser */ }
  }
  const failures = [];
  const check = (ok, what) => { console.log((ok ? 'ok   ' : 'FAIL ') + what); if (!ok) failures.push(what); };
  const errors = [];
  const open = async (size, hash = '') => {
    const page = await browser.newPage({ viewport: size });
    page.on('pageerror', e => errors.push(e.message));
    await page.goto(url.replace(/#.*$/, '') + hash);
    return page;
  };
  const base = served ? url.split('#')[0] : url;
  const go = (page, hash) => page.goto(base + hash);

  // Overview: the tiles open the Findings tab filtered to what they count.
  let page = await open({ width: 1366, height: 900 });
  const tile = page.locator('a.tile[href="#causes?review=open"]');
  const awaiting = +(await tile.locator('b').innerText());
  await tile.click();
  const shown = await page.locator('#filter-shown').innerText();
  check(shown.startsWith(awaiting + ' of '), `"Awaiting review" opens its ${awaiting} causes (${shown})`);

  // Select for fix ticks the lead's cause into the fix command.
  await go(page, '');
  const lead = page.locator('button[data-pick]');
  if (await lead.count()) {
    const id = await lead.getAttribute('data-pick');
    await lead.click();
    check((await page.locator('#command').innerText()).endsWith(id), `Select for fix adds ${id} to /fix-audit`);
    // A ticked cause the filters hide is still counted.
    await go(page, '#causes');
    await page.fill('#filter-text', 'zzzz-matches-nothing');
    check((await page.locator('#picked').innerText()).includes('hidden by filters'), 'a hidden ticked cause is counted');
    await page.click('#pick-clear');
    check(await page.locator('#picked').isHidden(), 'Clear empties the selection');
  }

  // Prevention: the ticked parts survive a refresh, and an empty command can't be copied.
  await go(page, '#apply');
  await page.locator('input.area[value="design"]').uncheck();
  await page.reload();
  check(!(await page.locator('input.area[value="design"]').isChecked()), 'an unticked part stays unticked on refresh');
  check(!(await page.locator('input.area[value="observability"]').isChecked()), 'observability starts unticked');
  for (const box of await page.locator('input.area').all()) await box.uncheck();
  check(await page.locator('#apply-copy').isDisabled(), 'Copy is disabled with no part ticked');

  // The Agent panel, when served: the lead can be explained, and the panel opens as it was left.
  if (served) {
    await go(page, '');
    const explain = page.locator('.lead-card .agent-acts button[data-intent="explain"]');
    check(await explain.isVisible(), 'the lead card has Explain');
    await explain.click();
    check(await page.locator('#ask-pop').isVisible(), 'Explain on the lead opens the ask box');
    await page.keyboard.press('Escape');
    if (await page.locator('#agent-panel').isVisible()) await page.click('#ap-hide');
    await page.reload();
    check(await page.locator('#agent-panel').isHidden(), 'a closed Agent panel stays closed on refresh');
    await page.click('#agent-toggle');
    await page.reload();
    check(await page.locator('#agent-panel').isVisible(), 'an open Agent panel stays open on refresh');
  }
  await page.close();

  // A phone: no tab scrolls the page sideways.
  page = await open({ width: 390, height: 844 });
  for (const tab of await page.locator('nav.tabs button').all()) {
    await tab.click();
    const name = await tab.evaluate(button => button.firstChild.textContent);
    // The page, and every table box in the open tab, which scrolls on its own.
    const wide = await page.evaluate(() => Math.max(document.documentElement.scrollWidth,
      ...[...document.querySelectorAll('.panel.on .scroll')].map(box => box.scrollWidth + box.getBoundingClientRect().left)));
    check(wide <= 390, `${name} fits 390 px (widest ${Math.round(wide)})`);
  }
  await page.close();

  check(!errors.length, 'no script errors' + (errors.length ? ': ' + errors.join('; ') : ''));
  await browser.close();
  console.log(failures.length ? `${failures.length} failed` : 'all passed');
  process.exit(failures.length ? 1 : 0);
})();
