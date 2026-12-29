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

  // The status line opens the causes not checked yet, filtered to them.
  let page = await open({ width: 1366, height: 900 });
  const open_ = page.locator('p.status a[href="#causes?review=open"]');
  const awaiting = parseInt(await open_.innerText()) || await page.locator('details.cause').count();
  await open_.click();
  check(await page.locator('#causes').isVisible(), 'the status line switches to the Findings tab');
  const shown = await page.locator('#filter-shown').innerText();
  check(shown.startsWith(awaiting + ' of '), `"not checked yet" opens its ${awaiting} causes (${shown})`);

  // Each fix shows its own fix-audit command where it is read.
  await go(page, '');
  const fix = page.locator('#fix-1');
  if (await fix.count()) {
    check(await fix.isVisible() && /\/springboot-architecture:fix-audit .+ \S+$/.test(await fix.innerText()), 'Fix 1 shows its fix-audit command');
  }
  // A link to a cause lands on it, even when the cause holds a thousand findings.
  await go(page, '');
  for (const selector of ['.lead-card h2 a[href^="#C-"]', 'details.checked-item a[href^="#C-"]']) {
    const link = page.locator(selector).first();
    if (!(await link.count())) continue;
    const id = (await link.getAttribute('href')).slice(1);
    await go(page, '');
    if (selector.startsWith('details')) await link.evaluate(a => a.closest('details').open = true);
    await link.click();
    const top = await page.locator('#' + id).evaluate(card => card.getBoundingClientRect().top);
    check(top >= 0 && top < 900 * 0.6, `${selector.split(' ')[0]} link to ${id} lands on screen (top ${Math.round(top)})`);
  }

  // A harm row lands on the causes it kept, not on the top of the tab.
  await go(page, '#causes');
  const row = page.locator('table.summary tbody th button[data-harm]').last();
  const harm = await row.getAttribute('data-harm');
  await row.click();
  const kept = await page.locator(`.tier[data-harm="${harm}"]`).evaluate(tier => tier.getBoundingClientRect().top);
  check(kept >= 0 && kept < 900 * 0.6, `the ${harm} harm row lands on its causes (top ${Math.round(kept)})`);
  check(await row.evaluate(button => button.closest('tr').classList.contains('active')), 'the chosen harm row is highlighted');
  await page.click('#filter-reset');
  check(await page.locator('#filter-harm').inputValue() === '' && (await page.locator('#filter-shown').innerText())
    .startsWith(await page.locator('details.cause').count() + ' of '), 'Reset filters shows every cause again');

  // A search opens the rule group holding what it found.
  await go(page, '#causes');
  const grouped = page.locator('details.rule-group details.cause').first();
  if (await grouped.count()) {
    await page.fill('#filter-text', (await grouped.getAttribute('id')).toLowerCase());
    check(await grouped.evaluate(card => card.closest('details.rule-group').open), 'a search opens the group it matches');
    await page.fill('#filter-text', '');
  }
  // A ticked cause the filters hide is still counted.
  await page.evaluate(() => document.querySelectorAll('details.rule-group').forEach(group => group.open = true));
  check(await page.locator('#picked').isHidden(), 'the fix bar stays hidden until a cause is ticked');
  await page.locator('details.cause summary input').first().check();
  const bar = await page.locator('#picked').boundingBox();
  check(bar && bar.y + bar.height > 900 - 80, 'a ticked cause brings up the fix bar at the bottom of the screen');
  await page.fill('#filter-text', 'zzzz-matches-nothing');
  check((await page.locator('#picked').innerText()).includes('outside the current filters'), 'a hidden ticked cause is counted');
  await page.click('#pick-clear');
  check(await page.locator('#picked').isHidden(), 'Clear empties the selection');

  // Setting up the harness: the ticked parts survive a refresh, and an empty command can't be copied.
  await go(page, '#apply');
  await page.locator('input.area[value="design"]').uncheck();
  await page.reload();
  check(!(await page.locator('input.area[value="design"]').isChecked()), 'an unticked part stays unticked on refresh');
  check(!(await page.locator('input.area[value="observability"]').isChecked()), 'observability starts unticked');
  check(await page.evaluate(() => [...document.querySelectorAll('select')].every(select => getComputedStyle(select).appearance === 'none'
    && getComputedStyle(select).backgroundImage !== 'none')), 'every dropdown has the page\'s own look');
  if (await page.locator('#apply-command').count()) {
    await page.evaluate(() => scrollTo(0, 0));
    const command = await page.locator('.cmd.stays').boundingBox();
    check(command.y + command.height <= 900, 'the command stays in view while the choices are made');
    const ticked = await page.locator('#part-design').isChecked();
    await page.locator('label[for="part-design"]').click();
    check(ticked !== await page.locator('#part-design').isChecked(), 'a part\'s name ticks its box');
    await page.locator('label[for="part-design"]').click();
  }
  // A team's file can hold a level its rule doesn't offer: the tab still draws.
  const odd = await browser.newPage();
  odd.on('pageerror', e => errors.push(e.message));
  await odd.route(url.split('#')[0], async route => {
    const body = served ? await (await route.fetch()).text() : require('fs').readFileSync(path.resolve(target), 'utf8');
    await route.fulfill({ contentType: 'text/html', body: body.replace(/("LogLeakCheck\.credential": \{"level": )"error"/, '$1"new-only"') });
  });
  await odd.goto(base + '#apply');
  check(!(await odd.locator('#apply-command').count()) || (await odd.locator('#apply-command').textContent()).includes('apply_harness.py'),
    'a level the rule does not offer leaves the command in place');
  await odd.close();
  // How strict each rule is: a level changes what applying does, and the lines to save say so.
  if (await page.locator('tr[data-rule]').count()) {
    const impact = () => page.locator('#impact').innerText();
    const before = await impact();
    check(await page.locator('#choices').isHidden(), 'no lines to save while no level is changed');
    const rule = await page.evaluate(() => Object.keys(LEVELS).find(name => LEVELS[name].found && LEVELS[name].level === LEVELS[name].default
      && ['new-only', 'advice'].includes(LEVELS[name].default)));
    if (rule) {
      const row = page.locator(`tr[data-rule="${rule}"]`), level = row.locator('select');
      await row.evaluate(tr => tr.closest('details').open = true);
      const usual = await level.inputValue();
      await level.selectOption('error');
      check((await row.locator('.does').innerText()).startsWith('Fails until'), 'at error the row says it fails until fixed');
      check(await impact() !== before && (await impact()).includes('rules set to error'), 'at error the summary counts it as failing');
      check((await page.locator('#choice-lines').innerText()).includes(rule + '=error'), 'the line to save has the level');
      await page.reload();
      check(await level.inputValue() === 'error', 'a changed level stays on refresh');
      await level.selectOption('warn');
      check((await row.locator('.does').innerText()).includes('to decide'), 'at warn the row waits for a decision');
      await page.selectOption('#level-filter', 'open');
      check((await page.locator('#level-edits').innerText()) === '1 change, 1 hidden by the filter', 'a change the filter hides is counted');
      await page.selectOption('#level-filter', '');
      await level.selectOption(usual);
      check(await impact() === before && await page.locator('#choices').isHidden(), 'the old level brings back the summary');
    }
    const spare = page.locator('input.extra[value="--parallel-tests"]:not([data-on])');
    if (await spare.count()) {
      await spare.check();
      await page.locator('input.area[value="tests"]').uncheck();
      check(!(await page.locator('#apply-command').innerText()).includes('--parallel-tests'), 'parallel tests stay out without the tests part');
      await page.locator('input.area[value="tests"]').check();
      await spare.uncheck();
    }
    await go(page, '#apply?parts=design&levels=LogLeakCheck.credential=new-only,CodeRulesTests.testsAreNotDisabled=nonsense');
    check(await page.locator('#choices').isHidden(), 'a level the rule does not offer is ignored in the address');
    check((await page.locator('tr[data-rule="CodeRulesTests.testsAreNotDisabled"] .does').textContent()) === 'Not installed',
      'a rule of an unticked part says it is not installed');
    check(await page.locator('tr[data-rule="CodeRulesTests.testsAreNotDisabled"] select').isDisabled(), 'and offers no level to choose');
    const heading = part => page.locator(`details.levels[data-part="${part}"] .how`).innerText();
    check((await heading('tests')).endsWith('not being installed: tick Tests above to include them')
      && !(await heading('design')).includes('installed'), 'the heading of an unticked part says how to include it');
    await go(page, '#apply?parts=design&levels=CodeRulesTests.testsAreNotDisabled=warn');
    check(await page.locator('#choices').isHidden(), 'a changed rule of an unticked part gives no line to save');
    const leak = page.locator('tr[data-rule="LogLeakCheck.credential"]');
    check((await leak.locator('td.num').innerText()).includes('Not run') && (await leak.locator('option').allInnerTexts()).join() === 'Error,Warn',
      'a log check reads "not run", never 0, and offers no new-only');
    const extra = page.locator('input.extra:enabled').first();
    if (await extra.count()) {
      const flag = await extra.getAttribute('value');
      await extra.check();
      check((await page.locator('#apply-command').innerText()).includes(' ' + flag), 'an extra puts its flag in the command');
      await page.reload();
      check(await extra.isChecked(), 'a ticked extra stays ticked on refresh');
      await extra.uncheck();
    }
  }
  for (const box of await page.locator('input.area').all()) await box.uncheck();
  check(await page.locator('#apply-copy').isDisabled(), 'Copy is disabled with no part ticked');

  // The plain file says it can be served; once served, or on paper, there is nothing to say.
  await go(page, '');
  check(await page.locator('#serve-hint').isVisible() === !served, 'the note on serving the page shows only in the plain file');
  await page.emulateMedia({ media: 'print' });
  check(!await page.locator('#serve-hint').isVisible(), 'and not in print');
  await page.emulateMedia({ media: null });

  // The Agent panel, when served: the lead can be explained, and the panel opens as it was left.
  if (served) {
    await go(page, '');
    const explain = page.locator('.lead-card .agent-acts button[data-intent="explain"]').first();
    check(await explain.isVisible(), 'Fix 1 has Explain');
    await explain.click();
    check(await page.locator('#ask-pop').isVisible(), 'Explain on Fix 1 opens the ask box');
    check(await page.locator('#ask-send').isVisible(), 'the ask box sends in one click');
    await page.keyboard.press('Escape');
    if (await page.locator('#agent-panel').isVisible()) await page.click('#ap-hide');
    await page.reload();
    check(await page.locator('#agent-panel').isHidden(), 'a closed Agent panel stays closed on refresh');
    await page.click('#agent-toggle');
    await page.reload();
    check(await page.locator('#agent-panel').isVisible(), 'an open Agent panel stays open on refresh');

    // A reply's table is drawn as one, its cells escaped, and a wide one scrolls inside the bubble.
    const reply = ['Before | after', '', '| Code | Result |', '|:---|---:|', '| `a \\| b` | **1** failure |',
      '| <img src=x onerror=alert(1)> | ' + 'wide_'.repeat(40) + ' |', 'Done.'].join('\n');
    await page.route('**/conversation', route => route.fulfill({ json:
      { entries: [{ seq: 1, from: 'agent', at: '2026-01-01T00:00:00+00:00', text: reply, items: [] }], seen: 1 } }));
    await page.reload();
    const message = page.locator('.msg.agent');
    await message.waitFor();
    const cells = await message.locator('td').allInnerTexts();
    check(await message.locator('th').count() === 2 && cells.length === 4 && cells[0] === 'a | b' && cells[1] === '1 failure',
      `a table in a reply is drawn as a table (${cells.length} cells)`);
    check(await message.locator('img').count() === 0, 'HTML in a table cell stays text');
    check((await message.locator('p').allInnerTexts()).join() === 'Before | after,Done.', 'the text around a table stays text');
    check(await message.evaluate(div => div.scrollWidth <= div.clientWidth && document.querySelector('.ap-log').scrollWidth
      <= document.querySelector('.ap-log').clientWidth), 'a wide table does not widen the panel');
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
