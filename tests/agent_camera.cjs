'use strict';
const {chromium} = require('playwright');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const assert = require('node:assert/strict');

async function main() {
  const twin = process.argv.includes('--twin');
  const args = ['-m', 'skydive_interface.agent_camera', '--port', '0'];
  if (twin) args.push('--twin');
  const proc = spawn(process.env.PYTHON || 'python', args, {stdio:['ignore','pipe','inherit']});
  let browser;
  try {
    const base = await new Promise((resolve, reject) => {
      proc.once('exit', () => reject(Error('Agent server startup failed')));
      proc.stdout.once('data', chunk => resolve(new URL(String(chunk).split(/\s/)[0]).origin));
    });
    browser = await chromium.launch({executablePath:process.env.CHROME_EXE || undefined});
    const page = await browser.newPage();
    const requests = [];
    page.on('request', r => requests.push(new URL(r.url()).pathname));
    for (const view of twin ? ['left','top','right'] : ['head','right_wrist']) {
      await page.goto(base+'/?view='+view, {waitUntil:'domcontentloaded'});
      await page.waitForFunction(() => document.images.length === 1 && document.images[0].naturalWidth > 0);
      for (const verb of ['snapshot','stream','depth']) {
        const res = await page.request.get(base+'/api/camera/'+view+'/'+verb);
        assert.equal(res.status(),404);
      }
      assert.equal((await page.request.get(base+'/processed/'+view+'/snapshot')).status(),200);
    }
    assert.ok(requests.every(p => p === '/' || p.startsWith('/processed/')));
    await page.route('**/status', route => route.fulfill({json:{ok:false}}));
    await page.waitForFunction(() => !document.images[0].hasAttribute('src'));
    console.log('Agent page, MJPEG, snapshots, raw isolation and blanking passed.');
  } finally {
    await browser?.close();
    if (proc.exitCode === null) {
      const done = once(proc, 'exit');
      proc.kill();
      await done;
    }
  }
}
main().catch(e => {console.error(e); process.exitCode = 1;});
