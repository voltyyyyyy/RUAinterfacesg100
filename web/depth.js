// An aligned packet contains two display images and one row-major uint16 Z map.
// Keep a single packet so a click always probes the exact frame on screen.
const $ = selector => document.querySelector(selector);

async function decode(url, type) {
  if (!url.startsWith('data:image/' + type + ';base64,')) throw Error('Invalid depth packet');
  const image = new Image();
  image.src = url;
  await image.decode();
  return image;
}

async function packet(id, signal) {
  const response = await fetch('/api/camera/' + encodeURIComponent(id) + '/depth', {
    cache: 'no-store', signal,
  });
  if (!response.ok) throw Error('No aligned frame');
  const data = await response.json();
  const { width, height } = data;
  const [rgb, depth] = await Promise.all([
    decode(data.rgb_url, 'jpeg'), decode(data.depth_url, 'png'),
  ]);
  const bytes = atob(data.depth_mm);
  if (bytes.length !== width * height * 2 || [rgb, depth].some(img =>
    img.naturalWidth !== width || img.naturalHeight !== height)) throw Error('Unaligned frame');
  const values = new Uint8Array(bytes.length);
  for (let i = 0; i < bytes.length; ++i) values[i] = bytes.charCodeAt(i);
  return { rgb, depth, width, height, map: new DataView(values.buffer) };
}

function paint(canvas, image, points) {
  const ctx = canvas.getContext('2d');
  if (canvas.width !== image.width) canvas.width = image.width;
  if (canvas.height !== image.height) canvas.height = image.height;
  ctx.drawImage(image, 0, 0);
  const scale = image.width / Math.max(1, canvas.clientWidth);
  points.forEach(({ x, y }, i) => {
    ctx.save();
    ctx.translate(x + .5, y + .5);
    ctx.scale(scale, scale);
    ctx.fillStyle = ctx.strokeStyle = i ? '#ffc182' : '#75c5ff';
    ctx.shadowColor = '#05070a';
    ctx.shadowBlur = 3;
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.arc(0, 0, 7, 0, Math.PI * 2);
    ctx.stroke();
    ctx.fillRect(-1, -1, 2, 2);
    ctx.font = 'bold 15px sans-serif';
    ctx.fillText(i ? 'B' : 'A', x > image.width * .85 ? -20 : 11, y < 12 * scale ? 13 : -4);
    ctx.restore();
  });
}

export function inspectDepth(id) {
  const rgb = $('#probe-rgb');
  const map = $('#probe-depth');
  const hint = $('#hint');
  const buttons = document.querySelectorAll('#image-modes button');
  const points = [];
  let frame, timer, request;

  function draw() {
    let a, b;
    if (frame) {
      if (!rgb.hidden) paint(rgb, frame.rgb, points);
      paint(map, frame.depth, points);
      [a, b] = points.map(({ x, y }) => frame.map.getUint16(2 * (y * frame.width + x), true));
      hint.textContent = ['Select point A', 'Select point B', 'Select again to start a new pair'][points.length];
    }
    const reading = z => z === undefined ? '—' : z === 0 ? 'No reading' : z + ' mm';
    $('#a').textContent = reading(a);
    $('#b').textContent = reading(b);
    $('#delta').textContent = a && b ? (b > a ? '+' : '') + (b - a) + ' mm' : '—';
    $('#clear').disabled = !points.length;
  }

  function clear() {
    points.length = 0;
    draw();
  }
  $('#clear').onclick = clear;
  rgb.onclick = map.onclick = e => {
    if (!frame) return;
    const rect = e.currentTarget.getBoundingClientRect();
    const x = Math.min(frame.width - 1, Math.floor((e.clientX - rect.left) * frame.width / rect.width));
    const y = Math.min(frame.height - 1, Math.floor((e.clientY - rect.top) * frame.height / rect.height));
    if (x < 0 || y < 0) return;
    if (points.length === 2) points.length = 0;
    points.push({ x, y });
    draw();
  };

  // At most one request in flight and four frames/sec while inspection is open.
  async function refresh(signal) {
    const started = performance.now();
    try {
      const next = await packet(id, AbortSignal.any([signal, AbortSignal.timeout(2500)]));
      if (signal.aborted) return;
      if (frame && (next.width !== frame.width || next.height !== frame.height)) points.length = 0;
      frame = next;
      $('#paired').hidden = false;
      $('#enlarged').hidden = true;
      draw();
    } catch {
      if (signal.aborted) return;
      frame = null;
      $('#paired').hidden = true;
      $('#enlarged').hidden = false;
      hint.textContent = 'Waiting for aligned depth. Showing RGB.';
      clear();
    }
    timer = setTimeout(() => refresh(signal), Math.max(0, started + (frame ? 250 : 1000) - performance.now()));
  }

  function stop() {
    request?.abort();
    clearTimeout(timer);
    request = null;
  }

  function select(mode) {
    buttons.forEach(button => button.setAttribute('aria-pressed', button.dataset.mode === mode));
    $('#probe').hidden = mode === 'rgb';
    if (mode === 'rgb') {
      stop();
      $('#enlarged').hidden = false;
      return;
    }
    rgb.hidden = mode === 'depth';
    if (request) return draw();
    hint.textContent = 'Loading aligned depth…';
    $('#paired').hidden = true;
    $('#enlarged').hidden = false;
    frame = null;
    clear();
    request = new AbortController();
    refresh(request.signal);
  }

  $('#image-modes').hidden = !id;
  buttons.forEach(button => { button.onclick = () => select(button.dataset.mode); });
  select(id ? 'pair' : 'rgb');
  return () => {
    stop();
    frame = null;
    for (const node of [rgb, map, $('#clear'), ...buttons]) node.onclick = null;
  };
}
