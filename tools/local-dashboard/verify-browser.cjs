function launchBrowser({ handleSignals = true } = {}) {
  const { chromium } = require('playwright-core');
  return chromium.launch({
    executablePath: process.env.OPENRSI_CHROME_PATH,
    handleSIGINT: handleSignals,
    handleSIGTERM: handleSignals,
    handleSIGHUP: handleSignals,
    args: ['--disable-background-networking', '--disable-component-update', '--no-first-run'],
  });
}

async function withGuardedPage(browser, { url, viewport, reads, handle }, use) {
  const { origin } = new URL(url);
  const context = await browser.newContext({ locale: 'en-US', serviceWorkers: 'block', viewport, offline: !!reads });
  const errors = [];
  let page, result;
  let closing = false;
  try {
    await context.route('**/*', async route => {
      const request = route.request();
      const target = new URL(request.url());
      const method = request.method();
      const path = target.pathname + target.search;
      const description = `${method} ${target.href}`;
      if (target.origin === origin) {
        try {
          if (method === 'GET') {
            if (!reads) return await route.continue();
            if (Object.hasOwn(reads, path)) return await route.fulfill(reads[path]);
          }
          const handled = handle?.(route, request, path);
          if (handled) return await handled;
        } catch (error) {
          if (!closing) errors.push(new Error(`${description}: ${error.message}`, { cause: error }));
          return route.abort('failed').catch(() => {});
        }
      }
      errors.push(new Error(`Unexpected request: ${description}`));
      return route.abort('blockedbyclient').catch(() => {});
    });
    page = await context.newPage();
    page.setDefaultTimeout(5000);
    page.on('pageerror', error => errors.push(error));
    await page.goto(url);
    result = await use(page);
  } catch (error) {
    errors.unshift(error);
  }
  closing = true;
  await page?.close().catch(error => errors.push(error));
  await context.unrouteAll({ behavior: 'ignoreErrors' }).catch(error => errors.push(error));
  try {
    await context.close();
  } catch (error) {
    errors.push(error);
  }
  if (errors.length > 1) throw new AggregateError(errors, 'Dashboard verification failed');
  if (errors.length) throw errors[0];
  return result;
}

module.exports = { launchBrowser, withGuardedPage };
