// Optional Playwright smoke test. This always creates its own local simulator.
'use strict';
const { chromium } = require('playwright');
const { spawn } = require('node:child_process');
const assert = require('node:assert/strict');
const { once } = require('node:events');
const { resolve } = require('node:path');
const { setTimeout: wait } = require('node:timers/promises');

const root = resolve(__dirname, '..');
const station = process.argv.includes('--sg100');

function startSimulator() {
  // Let the OS allocate a free port, so a running adapter cannot be targeted.
  const program = [
    'import socket, uvicorn',
    'from skydive_interface.server import create_app',
    'sock = socket.socket()',
    'sock.bind(("127.0.0.1", 0))',
    station ? 'from skydive_interface.sg100 import Simulation\napp = create_app(Simulation())' : 'app = create_app()',
    'print(sock.getsockname()[1], flush=True)',
    'config = uvicorn.Config(app, log_level="warning", access_log=False)',
    'uvicorn.Server(config).run(sockets=[sock])',
  ].join('\n');
  return spawn(process.env.PYTHON || 'python', ['-B', '-c', program], {
    cwd: root, stdio: ['ignore', 'pipe', 'inherit'],
  });
}

async function exercise(page, url) {
  const button = name => page.getByRole('button', { name, exact: true });
  const click = name => button(name).click();
  const state = async () => (await page.request.get(url + '/api/state')).json();
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  page.setDefaultTimeout(15000);
  await page.goto(url, { waitUntil: 'domcontentloaded' });
  assert.equal((await state()).mode, 'simulator');
  await page.waitForFunction(() => {
    const frames = [...document.querySelectorAll('.camera img')];
    return frames.length === 3 && frames.every(img => img.naturalWidth > 0);
  });

  assert.ok(await page.locator('#camera-look').isHidden());
  if (station) {
    assert.deepEqual(await page.locator('.cam-label span').allTextContents(),
      ['Simulated · Tabletop', 'Simulated · Wrist', 'Simulated · MuJoCo']);
    assert.match(await page.locator('.hand-health').innerText(), /^Simulated/);
    for (const [width,height] of [[1440,900],[1280,720],[1024,600],[800,600],[390,844]]) {
      await page.setViewportSize({width,height});
      await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
      assert.equal(await page.locator('[data-op]').count(),72);
      const fits = await page.evaluate(() => {
        const doc = document.documentElement;
        return doc.scrollWidth <= innerWidth && doc.scrollHeight <= innerHeight &&
          [...document.querySelectorAll('[data-op], .camera, .stop, #halt, #reset, .hand-source button, .presets button')]
            .every(el => {
              const r = el.getBoundingClientRect();
              return r.width > 0 && r.left >= 0 && r.top >= 0 && r.right <= innerWidth &&
                r.bottom <= innerHeight && el.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));
            });
      });
      assert.ok(fits, 'Station must fit at '+width+'x'+height);
    }
    await page.setViewportSize({width:1280,height:720});
    const sent = [];
    page.on('request', req => {
      if (req.method() === 'POST') sent.push([new URL(req.url()).pathname,req.postDataJSON()]);
    });
    await click('RM65 arm step 10°');
    const startZ = (await state()).arms.rm65.measured.cartesian.position_mm[2];
    await button('RM65 arm move Up 5 mm').click({delay:500});
    await page.waitForFunction(z => Math.abs(Number(document.querySelectorAll('.axis-reading .measured')[2].textContent) - z) < .05, startZ+5);
    assert.deepEqual(sent,[['/api/move',{arm:'rm65',direction:'up',distance_mm:5,free_angle:false}]]);
    assert.match(await page.locator('[data-arm=rm65] [role=status]').innerText(),/up 5 mm.*Accepted/);
    await click('SG100 right hand Close by 5 percentage points');
    await page.waitForFunction(() => document.querySelector('.gripper .measured').textContent === '95%');
    assert.deepEqual(sent.at(-1),['/api/gripper',{arm:'sg100',delta_pct:-5}]);
    await click('SG100 right hand Close gripper');
    await page.waitForFunction(() => document.querySelector('.gripper .measured').textContent === '0%');
    await click('Default pose');
    await page.waitForFunction(z =>
      document.querySelector('.gripper .measured').textContent === '100%' &&
      Math.abs(Number(document.querySelectorAll('.axis-reading .measured')[2].textContent) - z) < .05, startZ);
    assert.deepEqual(sent.at(-1),['/api/station/default',{confirmed:true}]);
    await click('RM65 arm step 20°');
    await click('SG100 right hand step 20°');
    await page.waitForFunction(() => document.querySelector('[aria-label="SG100 right hand Index lateral increase"]').disabled);
    assert.ok(await button('SG100 right hand Index lateral increase').isDisabled());
    const rejected = page.waitForResponse('**/api/move');
    await click('RM65 arm Roll increase');
    assert.match((await (await rejected).json()).detail, /smaller step/);
    await click('RM65 arm J1 increase');
    await click('SG100 right hand Thumb CMC increase');
    await page.waitForFunction(() => {
      const angle = arm => parseFloat(document.querySelector(
        '[data-arm=' + arm + '] .joint-grid .measured').textContent);
      return angle('rm65') === 8 && angle('sg100') === 100;
    });
    assert.equal(await page.locator('.camera img').count(), 3);
    const beforePress = sent.length;
    await button('RM65 arm move Down 5 mm').hover();
    await page.mouse.down();
    const stop = page.waitForResponse('**/api/stop');
    await page.keyboard.press('Escape');
    await page.mouse.up();
    await stop;
    assert.deepEqual(sent.slice(beforePress), [['/api/stop',{arm:'all'}]]);
    assert.deepEqual(sent.at(-1),['/api/stop',{arm:'all'}]);
    await click('Enlarge Simulated · MuJoCo');
    await page.locator('dialog[open]').waitFor();
    await page.keyboard.press('Escape');
    assert.deepEqual(errors, []);
    return;
  }

  await click('Enlarge Top camera');
  const map = page.locator('#probe-depth');
  await map.waitFor();
  await page.locator('#probe-rgb').click({ position: { x: 45, y: 35 } });
  await map.click({ position: { x: 165, y: 245 } });
  const depths = await page.locator('.readings output').allInnerTexts();
  const [a, b, delta] = depths.map(value => Number.parseInt(value, 10));
  assert.ok(a > 0 && b > 0 && a !== b);
  assert.equal(delta, b - a);
  await click('Clear points');
  assert.equal(await page.locator('#a').innerText(), '—');
  await click('RGB');
  await page.locator('#enlarged').waitFor();
  assert.ok(await map.isHidden());
  await click('Depth');
  await map.waitFor();
  assert.ok(await page.locator('#probe-rgb').isHidden());
  await click('RGB + depth');
  await page.locator('#probe-rgb').waitFor();
  await click('Close');
  await click('Left arm Fine');
  await click('Left arm move Up');
  await page.waitForFunction(() => document.querySelector('.panel output').textContent.includes('Z 136'));
  await click('Right arm XL');
  await click('Right arm J1 increase');
  await page.waitForFunction(() => document.querySelectorAll('.panel')[1]
    .querySelector('.joint-grid .target').textContent === '20°');
  await click('Left arm Close gripper');
  await page.locator('.panel').first().locator('.gripper .target.limit').waitFor();
  assert.equal((await state()).arms.left.target.gripper_pct, 0);
  await click('Left arm Gripper increase');
  await page.waitForFunction(() => document.querySelector('.gripper .target').textContent === '5%');
  for (let i = 0; i < 5; i++) await click('Right arm J1 increase');
  await page.locator('.panel').last().locator('.joint-grid .target.limit').waitFor();
  assert.equal((await state()).arms.right.target.joints_deg[0], 110);
  await click('Reset Right arm');
  await page.waitForFunction(() => !document.querySelectorAll('.panel')[1].querySelector('.target.limit'));
  assert.equal((await state()).arms.left.target.gripper_pct, 5);
  await click('Reset all');
  await click('Right arm Normal');
  await click('Right arm Cartesian');

  // Two independent pointer captures, followed by a per-arm and a global stop.
  const session = await page.context().newCDPSession(page);
  const points = [];
  for (const name of ['Left arm move Up', 'Right arm move Up']) {
    const box = await button(name).boundingBox();
    points.push({ x: box.x + box.width / 2, y: box.y + box.height / 2, id: points.length + 1 });
  }
  await session.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: points });
  await page.waitForFunction(() => [...document.querySelectorAll('.status [role=status]')]
    .every(el => el.textContent === 'Holding'));
  await wait(520);
  const pair = (await state()).arms;
  assert.ok(pair.left.holding && pair.right.holding);
  assert.ok(pair.left.position_mm[2] > 136 && pair.right.position_mm[2] > 140);
  await button('Stop Left arm').evaluate(el => el.click());
  await page.waitForFunction(() => document.querySelector('.status [role=status]').textContent === 'Stopped');
  const stopped = (await state()).arms;
  assert.ok(!stopped.left.holding && stopped.right.holding);
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => [...document.querySelectorAll('.status [role=status]')]
    .every(el => el.textContent === 'Stopped'));
  await session.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
  assert.ok(!(await state()).arms.right.holding);

  await click('Right arm Joints');
  for (const [width, height] of [[1440, 900], [1280, 720], [1024, 768], [390, 844], [360, 800]]) {
    await page.setViewportSize({ width, height });
    const size = await page.evaluate(() => [document.documentElement.scrollWidth, document.documentElement.scrollHeight]);
    assert.equal(size[0], width, 'Horizontal overflow at ' + width);
    if (width >= 1024) assert.equal(size[1], height, 'Vertical overflow at ' + width);
  }

  // Exercise the live RGB display using only the local simulator's static frames.
  const caps = await (await page.request.get(url + '/api/capabilities')).json();
  const liveState = await state();
  caps.mode = liveState.mode = 'live';
  caps.cameras[2].id = 'overview';
  liveState.cameras.overview = liveState.cameras.right;
  await page.route('**/api/capabilities', route => route.fulfill({ json: caps }));
  await page.route('**/api/state', route => route.fulfill({ json: liveState }));
  await page.route('**/api/camera/overview/stream', route => route.continue({
    url: url + '/api/camera/right/stream',
  }));
  await page.setViewportSize({width: 1280, height: 720});
  await page.reload({ waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.querySelectorAll('.camera img')[1]?.naturalWidth);
  const filter = selector => page.locator(selector).evaluate(el => getComputedStyle(el).filter);
  const top = '.camera:nth-child(2) img';
  assert.match(await filter(top), /render-look/);
  assert.equal(await filter('.camera:last-child img'), 'none');
  await click('Enlarge Top camera');
  await map.waitFor();
  assert.equal(await filter('#probe-depth'), 'none');
  assert.equal(await filter('#probe-rgb'), 'none');
  assert.ok(await page.locator('#detail-look').isHidden());
  await click('RGB');
  assert.match(await filter('#enlarged'), /render-look/);
  await page.locator('#detail-look').click();
  assert.equal(await filter('#enlarged'), 'none');
  await click('Close');
  assert.equal(await filter(top), 'none');
  await page.locator('#camera-look').click();
  assert.match(await filter(top), /render-look/);
  for (const width of [390, 360]) {
    await page.setViewportSize({width, height: 800});
    assert.ok(await page.evaluate(() => document.querySelector('#halt').getBoundingClientRect().right <= innerWidth));
  }

  // An asymmetric, joint-only adapter, with no cameras or reset and one preset.
  const fixture = {
    name: 'Test rig', mode: 'simulator', cameras: [], reset: false, hold_timeout_ms: 450,
    arms: [{
      id: 'single', name: 'Tool', gripper: false, cartesian: false,
      joints: Array.from({ length: 7 }, (_, i) => ({ name: 'Axis ' + (i + 1), min_deg: -90, max_deg: 90 })),
    }],
    presets: { Custom: { deg: 7, mm: 1, grip: 5 } },
  };
  const robot = {
    ready: true, target: { joints_deg: Array(7).fill(0) }, measured: { joints_deg: Array(7).fill(2) },
  };
  const response = { mode: 'simulator', cameras: {}, arms: { single: robot } };
  await page.route('**/api/capabilities', route => route.fulfill({ json: fixture }));
  await page.route('**/api/state', route => route.fulfill({ json: response }));
  await page.route('**/api/joint', route => route.fulfill({ json: { accepted: true } }));
  await page.reload({ waitUntil: 'domcontentloaded' });
  await button('Tool Axis 7 decrease').waitFor();
  assert.equal(await page.locator('.panel').count(), 1);
  assert.equal(await page.locator('.gripper, .camera, .cartesian, .reset:visible, #reset:visible').count(), 0);
  assert.equal(await page.locator('.joint-grid .measured').first().innerText(), '2°');
  const request = page.waitForRequest('**/api/joint');
  await click('Tool Axis 7 decrease');
  assert.deepEqual((await request).postDataJSON(), { arm: 'single', joint: 7, delta_deg: -7 });
  assert.deepEqual(errors, []);
}

async function main() {
  const server = startSimulator();
  let browser;
  try {
    const port = await new Promise((resolve, reject) => {
      server.once('error', reject);
      server.once('exit', () => reject(Error('Simulator exited during startup')));
      server.stdout.once('data', data => resolve(Number(data.toString().trim())));
    });
    assert.ok(Number.isInteger(port) && port > 0);
    browser = await chromium.launch({ executablePath: process.env.CHROME_EXE || undefined, channel: process.env.CHROME_CHANNEL || undefined });
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, hasTouch: true });
    await exercise(page, 'http://127.0.0.1:' + port);
    console.log(station ? 'Passed SG100 station checks.' :
      'Passed camera, depth, controls, limits, reset, multi-touch, layout and custom adapter checks.');
  } finally {
    await browser?.close();
    if (server.pid && server.exitCode === null) {
      const exited = once(server, 'exit');
      server.kill('SIGTERM');
      await exited;
    }
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
