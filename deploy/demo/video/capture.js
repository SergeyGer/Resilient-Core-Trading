// Headless screenshot helper for the generated demo video.
// Usage: node capture.js --url http://127.0.0.1:18080/ --out shot.png --wait 2500
//        node capture.js --html-file scene.html --out shot.png
const puppeteer = require('puppeteer');
(async () => {
  const argv = process.argv.slice(2);
  const args = {};
  for (let i = 0; i < argv.length; i += 2) args[argv[i]] = argv[i + 1];
  const width = parseInt(args['--width'] || '1920');
  const height = parseInt(args['--height'] || '1080');
  const wait = parseInt(args['--wait'] || '1500');
  const browser = await puppeteer.launch({
    headless: 'new',
    args: ['--no-sandbox', '--disable-dev-shm-usage', '--force-device-scale-factor=1'],
  });
  const page = await browser.newPage();
  await page.setViewport({width, height, deviceScaleFactor: 1});
  if (args['--html-file']) {
    await page.goto('file://' + require('path').resolve(args['--html-file']),
                    {waitUntil: 'load'});
  } else {
    await page.goto(args['--url'], {waitUntil: 'networkidle2', timeout: 60000});
  }
  const waitText = args['--wait-text'];
  if (waitText) {
    await page.waitForFunction(
      text => document.body && document.body.innerText.includes(text),
      {timeout: parseInt(args['--wait-timeout'] || '30000'), polling: 500}, waitText);
  }
  await new Promise(resolve => setTimeout(resolve, wait));
  await page.screenshot({path: args['--out']});
  await browser.close();
})();
