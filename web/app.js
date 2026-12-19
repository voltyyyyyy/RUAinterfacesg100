import { direction } from './rm65.js';
import { Cameras } from './cameras.js';

const paths = {
  reset: 'M3 4v6h6 M3.5 10A9 9 0 1 1 5 18',
  stop: 'M4 6Q4 4 6 4H18Q20 4 20 6V18Q20 20 18 20H6Q4 20 4 18Z',
  camera: 'M5 6h9q2 0 2 2v8q0 2-2 2H5q-2 0-2-2V8q0-2 2-2Z M16 10l6-3v10l-6-3',
  expand: 'M3 9V3h6 M15 3h6v6 M21 15v6h-6 M9 21H3v-6',
  arm: 'M3 21h13M5 21v-3h9v3M7 18l-2-7m5 7 1-7 M5 10a3 3 0 1 1 6 0 3 3 0 1 1-6 0M8 7l7-4a2.5 2.5 0 0 1 3 4l-7 5M18 7l2 4M17 13l3-2 3 2M17 13v3m6-3v3',
  grip: 'M5 3v6l4 4v3h6v-3l4-4V3M9 3v5l3 3 3-3V3 M9 16v4h6v-4',
  plus: 'M5 12h14 M12 5v14',
  minus: 'M5 12h14',
  left: 'M20 12H4m7-7-7 7 7 7',
  right: 'M4 12h16m-7-7 7 7-7 7',
  forward: 'M12 20V4m-7 7 7-7 7 7',
  back: 'M12 4v16m-7-7 7 7 7-7',
  up: 'M5 13l7-7 7 7M5 19l7-7 7 7',
  down: 'M5 5l7 7 7-7M5 11l7 7 7-7',
  origin: 'M12 4a8 8 0 1 0 .01 0M12 1v6m0 10v6M1 12h6m10 0h6M10 12a2 2 0 1 0 4 0 2 2 0 1 0-4 0',
  z: 'M12 2v20M8 6l4-4 4 4 M8 18l4 4 4-4',
  activity: 'M2 12h5l3-8 5 16 3-8h4',
  close: 'M5 5l14 14M5 19 19 5',
};
const $ = selector => document.querySelector(selector);

function icon(name) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  const path = document.createElementNS(svg.namespaceURI, 'path');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('aria-hidden', 'true');
  path.setAttribute('d', paths[name]);
  svg.append(path);
  return svg;
}

function populateIcons(root) {
  for (const marker of root.querySelectorAll('[data-icon]')) marker.replaceWith(icon(marker.dataset.icon));
}

function element(tag, className, text = '') {
  const node = document.createElement(tag);
  node.className = className;
  node.textContent = text;
  return node;
}

async function api(path, data) {
  const options = { cache: 'no-store', signal: AbortSignal.timeout(data ? 3000 : 1400) };
  if (data) {
    Object.assign(options, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data),
      keepalive: path === 'stop',
    });
  }
  const response = await fetch('/api/' + path, options);
  const result = await response.json();
  if (!response.ok) throw Error(typeof result.detail === 'string' ? result.detail : 'Command rejected');
  return result;
}

let noticeTimer;
function notify(error) {
  const notice = $('#notice');
  notice.textContent = error.message || String(error);
  notice.hidden = false;
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => { notice.hidden = true; }, 4000);
}

// One outstanding gesture per arm. Keep a hold token scoped to this press so a
// late pointer release can never stop a subsequent hold or the other arm.
function gestures(arm, timeout, jog = api) {
  let press;
  const renewDelay = Math.min(120, timeout / 4);

  async function stopHold(hold_id) {
    try {
      await api('stop', { arm, hold_id });
    } catch (error) {
      if (error.message !== 'Hold has ended') notify(error);
    }
  }

  function release(click = false) {
    if (!press) return;
    const old = press;
    press = null;
    clearTimeout(old.timer);
    old.button.classList.remove('pressing');
    if (old.token) stopHold(old.token);
    else if (click && !old.started) jog(old.kind, old.payload).catch(notify);
  }

  async function hold(job) {
    if (press !== job) return;
    job.started = true;
    try {
      const { hold_id } = await api('hold', { kind: job.kind, ...job.payload });
      if (press !== job) {
        if (hold_id) await stopHold(hold_id);
        return;
      }
      if (!hold_id) return release();
      job.token = hold_id;
      async function renew() {
        if (press !== job) return;
        try {
          await api('hold', { arm, hold_id });
          if (press === job) job.timer = setTimeout(renew, renewDelay);
        } catch (error) {
          if (press !== job) return;
          release();
          if (error.message !== 'Hold has ended') notify(error);
        }
      }
      job.timer = setTimeout(renew, renewDelay);
    } catch (error) {
      if (press === job) {
        release();
        notify(error);
      }
    }
  }

  function bind(button, kind, args, repeat) {
    const payload = () => ({ arm, ...args() });
    button.oncontextmenu = e => e.preventDefault();
    button.onpointerdown = e => {
      if (e.button !== 0 || button.disabled || press) return;
      button.setPointerCapture(e.pointerId);
      button.classList.add('pressing');
      const job = { id: e.pointerId, button, kind, payload: payload() };
      press = job;
      const single = button.dataset.single && Math.abs(job.payload.delta_deg) > 1;
      if (repeat && !single) job.timer = setTimeout(() => hold(job), 300);
    };
    button.onpointerup = e => {
      if (press?.id === e.pointerId) release(true);
    };
    button.onpointercancel = button.onlostpointercapture = e => {
      if (press?.id === e.pointerId) release();
    };
    // Keyboard, screen reader and semantic clicks have no pointer sequence.
    button.onclick = e => {
      if (e.detail === 0 && !press) jog(kind, payload()).catch(notify);
    };
    button.onkeydown = e => { if (e.repeat) e.preventDefault(); };
  }
  return { bind, release };
}

function choices(group, name, labels, initial, onChange) {
  group.setAttribute('aria-label', name);
  const buttons = labels.map(label => {
    const button = element('button', '', label);
    button.setAttribute('aria-label', name + ' ' + label);
    button.onclick = () => select(label);
    group.append(button);
    return button;
  });
  function select(selected) {
    buttons.forEach((button, i) => button.setAttribute('aria-pressed', labels[i] === selected));
    onChange(selected);
  }
  select(initial);
}

const format = (n, units) => Number.isFinite(n) ? Number(n.toFixed(capabilities?.ui_control ? 3 : 2)) + units : '—';
const atLimit = (value, lower, upper) =>
  Number.isFinite(value) && (value <= lower + 1e-6 || value >= upper - 1e-6);

function readout(container, label, units, min, max) {
  const pair = element('div', 'pair');
  const target = element('span', 'target');
  const measured = element('span', 'measured');
  pair.append(target, measured);
  pair.setAttribute('role', 'group');
  pair.title = min === undefined ? 'Target / measured' :
    label + ' · ' + format(min, units) + ' to ' + format(max, units);
  container.append(pair);
  let previous;
  return (goal, actual, limited = false) => {
    if (previous && previous[0] === goal && previous[1] === actual && previous[2] === limited) return;
    previous = [goal, actual, limited];
    target.textContent = format(goal, units);
    measured.textContent = format(actual, units);
    target.classList.toggle('limit', limited || atLimit(goal, min, max));
    measured.classList.toggle('limit', atLimit(actual, min, max));
    pair.setAttribute('aria-label', label + ' target ' + target.textContent + ', measured ' + measured.textContent);
  };
}

function makePanel(spec, index, caps) {
  const { id: arm, name } = spec;
  const station = caps.name === 'RM65 + SG100';
  const hand = station && arm === 'sg100';
  const gesturesOnly = caps.single_step && arm === 'sg100';
  const showDirections = caps.single_step && arm === 'rm65';
  const axisValues = [];
  let pending = false;
  let action = '';
  let serial = 0;
  let pressed = null;
  const el = $('#panel').content.firstElementChild.cloneNode(true);
  const q = selector => el.querySelector(selector);
  el.dataset.arm = arm;
  el.setAttribute('aria-label', name);
  q('h2 span').textContent = name;
  q('h2').title = name;
  async function jog(kind, payload) {
    try {
      const result = await api(kind, payload);
      if (!result.accepted && result.message) notify(result.message);
    } finally {
      refreshStation();
    }
  }
  const input = gestures(arm, caps.hold_timeout_ms, caps.ui_control ? jog : api);
  const free = q('.toggle input');
  let cartesian = Boolean(spec.cartesian && index === 0);
  let step = caps.presets.Normal ?? Object.values(caps.presets)[0];

  function units() {
    if (caps.ui_control) {
      q('.units').textContent = caps.single_step || step.deg > 1 ? '单步' : 'Hold to repeat';
      return;
    }
    q('.units').textContent = (cartesian && !station ? step.mm + ' mm · ' : '') +
      (station ? (hand ? 'Finger joints' : 'Joints + wrist') : step.deg + '°');
  }

  async function singleStep(b, kind, args) {
    if (pending || b.disabled) return;
    const payload = { arm, ...args() };
    const id = ++serial;
    const delta = payload.delta_deg ?? payload.delta_pct;
    const label = payload.joint ? 'J' + payload.joint : payload.direction || 'Opening';
    const amount = kind === 'gripper' && delta == null ? payload.position_pct + '%' :
      payload.distance_mm ? payload.distance_mm + ' mm' :
      (delta > 0 ? '+' : '') + delta + (kind === 'gripper' ? '%' : '°');
    action = gesturesOnly ? b.textContent : '#' + id + ' ' + label + ' ' + amount;
    pending = true;
    q('[role=status]').textContent = action + ' · Sending';
    el.querySelector('.last-step')?.classList.remove('last-step');
    b.classList.add('last-step');
    try {
      const result = await api(kind, payload);
      if (serial === id) {
        action += result.accepted ? ' · Accepted' : ' · No change';
        if (!result.accepted && result.message) notify(result.message);
      }
    } catch (error) {
      if (serial === id) action += ' · Check feedback';
      notify(error);
    } finally {
      pending = false;
      refreshStation();
    }
  }

  function button(parent, label, kind, args, repeat = true) {
    const b = element('button', '');
    b.setAttribute('aria-label', name + ' ' + label);
    b.dataset.op = kind;
    if (caps.ui_control) b.dataset.single = "true";
    b.disabled = true;
    if (station || caps.single_step) {
      b.onpointerdown = () => { pressed = b; };
      b.onpointercancel = () => { pressed = null; };
      b.onclick = e => {
        // A stop or lost focus during a slow pointer press cancels the release.
        const valid = !e.detail || pressed === b;
        pressed = null;
        if (valid) singleStep(b, kind, args);
      };
      b.onkeydown = e => { if (e.repeat) e.preventDefault(); };
      b.oncontextmenu = e => e.preventDefault();
    } else input.bind(b, kind, args, repeat);
    parent.append(b);
    return b;
  }

  function adjust(parent, label, kind, params, joint) {
    const row = element('div', 'adjust');
    const title = element('span', 'label', label);
    title.title = label;
    row.append(title);
    const update = readout(row, name + ' ' + label, '°', joint?.min_deg, joint?.max_deg);
    for (const sign of [-1, 1]) {
      const verb = sign > 0 ? 'increase' : 'decrease';
      const b = button(row, label + ' ' + verb, kind, () => ({ ...params, delta_deg: step.deg * sign }));
      if (caps.ui_control && kind === 'joint') {
        b.dataset.joint = params.joint;
        b.dataset.direction = sign;
      }
      b.append(icon(sign > 0 ? 'plus' : 'minus'));
      const effect = sign > 0 ? joint?.positive_label : joint?.negative_label;
      if (showDirections) b.append(element('span', 'effect', '待反馈'));
      if (effect) {
        b.title = effect;
        b.setAttribute('aria-description', effect);
        const hint = effect.replace(sign > 0 ? /^[+]\s*/ : /^[−-]\s*/, '');
        b.append(element('span', 'effect', hint));
      }
    }
    parent.append(row);
    if ((!station && !caps.single_step) || !joint) return update;
    const buttons = [...row.querySelectorAll('button')];
    return (goal, actual, limited, angles) => {
      update(goal, actual, limited);
      buttons.forEach((b, i) => {
        const remaining = i ? joint.max_deg - goal : goal - joint.min_deg;
        const blocked = Number.isFinite(goal) && remaining + 1e-9 < step.deg;
        b.disabled ||= blocked;
        b.classList.toggle('overstep', blocked);
        b.title = blocked ? step.deg + '° exceeds range · ' +
          format(Math.max(0, remaining), '°') + ' available' : b.getAttribute('aria-label');
        if (showDirections) {
          const [hint, detail] = direction(angles, params.joint, i ? step.deg : -step.deg);
          b.querySelector('.effect').textContent = hint;
          if (!blocked) b.title = detail;
          b.setAttribute('aria-label', label + (i ? ' 正转 ' : ' 反转 ') + hint);
        }
        b.setAttribute('aria-description', b.title);
      });
    };
  }

  const presetNames = Object.keys(caps.presets).filter(key => {
    const degrees = caps.presets[key].deg;
    if (caps.single_step && arm === 'sg100' && degrees < 3) return false;
    return spec.max_step_deg == null || degrees <= spec.max_step_deg;
  });
  choices(q('.presets'), name, presetNames, presetNames.includes('Normal') ? 'Normal' : presetNames[0],
    selected => {
      input.release();
      step = caps.presets[selected];
      units();
    });
  for (const b of el.querySelectorAll('.presets button')) {
    const p = caps.presets[b.textContent];
    b.title = [p.deg + '°', !station && spec.cartesian && p.mm + ' mm', spec.gripper && p.grip + '% gripper']
      .filter(Boolean).join(' · ');
    if (station || caps.ui_control) {
      b.textContent = p.deg + '°';
      b.title = (arm === 'sg100' ? 'Finger joints' : 'Arm joints and wrist') + ' · ' + b.textContent;
      b.setAttribute('aria-label', name + ' step ' + b.textContent);
    }
  }

  let grid = q('.joint-grid');
  if (hand) {
    const strip = element('div', 'hand-source');
    for (const source of ['Manual', 'MANUS']) {
      const b = element('button', '', source);
      b.dataset.source = source.toLowerCase();
      b.onclick = () => {
        if (b.getAttribute('aria-pressed') === 'true') return;
        input.release();
        clearAction();
        api('hand/source', {source: b.dataset.source}).catch(notify);
      };
      strip.append(b);
    }
    if (caps.mode === 'live') {
      const b = element('button', 'enable-hardware', 'Enable hardware');
      b.onclick = () => api('hand/enable', {}).catch(notify);
      strip.append(b);
    }
    q('.toolbar').append(element('span', 'hand-health', 'Loading…'));
    q('.gripper strong').textContent = 'Opening';
    q('.gripper').title = 'Estimated opening along the open to closed pose';
    q('.stop').before(strip);
    q('.joints').before(q('.gripper'));
    grid.classList.add('fingers');
  }
  if (showDirections) {
    q('.joints').classList.add('directions');
    q('.joints h3').textContent = '关节减角 / 加角 · 法兰预计主方向（基座系）';
  }
  const joints = gesturesOnly ? [] : spec.joints.map((joint, i) => {
    if (hand && [0,3,6,8].includes(i)) {
      grid = element('section', 'finger');
      grid.append(element('h4', '', joint.name.split(' ')[0]));
      q('.fingers').append(grid);
    }
    const axis = ['底座', '肩部', '肘部', '前臂', '腕部', '法兰'][i];
    const render = adjust(grid, showDirections ? joint.name + ' ' + axis : joint.name, 'joint', { joint: i + 1 }, joint);
    if (hand) grid.lastElementChild.querySelector('.label').textContent =
      'J' + (i + 1) + ' · ' + joint.name.split(' ')[1];
    return render;
  });
  q('.joint-grid').style.setProperty('--rows', Math.ceil(joints.length / 2));
  q('.joint-grid').classList.toggle('wide-names', spec.joints.some(j => j.name.length > 6));

  const rotations = [];
  if (spec.cartesian) {
    if (station) {
      q('.modes').remove();
      q('.pad').replaceChildren();
      q('.pad').classList.add('axis-pad');
      q('.cartesian h3').replaceChildren('Move · mm', element('span', '', 'Base axes · target / measured'));
      const distances = Object.values(caps.presets).map(p => p.mm).sort((a,b) => a-b);
      for (const [axis, negative, positive] of [['X','Back','Forward'], ['Y','Right','Left'], ['Z','Down','Up']]) {
        const row = element('div', 'axis-row');
        q('.pad').append(row);
        for (const sign of [-1,1]) {
          const direction = sign < 0 ? negative : positive;
          if (sign < 0) row.append(element('span', 'axis-direction', direction));
          for (const distance of sign < 0 ? [...distances].reverse() : distances) {
            const b = button(row, 'move ' + direction + ' ' + distance + ' mm', 'move',
              () => ({ direction:direction.toLowerCase(), distance_mm:distance, free_angle:free.checked }));
            b.textContent = (sign < 0 ? '−' : '+') + distance;
            b.title = direction + ' ' + distance + ' mm';
            b.dataset.distance = distance;
          }
          if (sign < 0) {
            const center = element('div', 'axis-reading');
            center.append(element('strong', '', axis));
            axisValues.push(readout(center, name + ' ' + axis, ''));
            row.append(center);
          } else row.append(element('span','axis-direction', direction));
        }
      }
      units();
    } else choices(q('.modes'), name, ['Cartesian', 'Joints'], cartesian ? 'Cartesian' : 'Joints', mode => {
      input.release();
      cartesian = mode === 'Cartesian';
      q('.cartesian').hidden = q('.toggle').hidden = !cartesian;
      q('.joints').hidden = cartesian;
      units();
    });
    free.setAttribute('aria-label', name + ' free angle');
    free.onchange = () => input.release();
    if (!station) for (const label of ['Forward', 'Back', 'Left', 'Right', 'Up', 'Down']) {
      const direction = label.toLowerCase();
      const b = button(q('.pad'), 'move ' + label, 'move', () => ({
        direction, distance_mm: step.mm, free_angle: free.checked,
      }));
      b.className = direction;
      b.append(icon(direction), label);
    }
    for (const axis of ['Roll', 'Pitch', 'Yaw']) {
      rotations.push(adjust(q('.rotations'), axis, 'move', { direction: axis.toLowerCase() }));
    }
  } else {
    q('.modes').remove();
    q('.toggle').remove();
    q('.cartesian').remove();
  }

  if (gesturesOnly) {
    q('.toolbar').remove();
    const area = q('.joints');
    area.className = 'hand-actions';
    area.replaceChildren(element('h3', '', '灵巧手 · 整手控制'));
    const row = element('div', 'gesture-row');
    area.append(row);
    for (const [gesture, label] of [['grasp', '抓握'], ['relax', '放松']]) {
      button(row, label, 'hand/gesture', () => ({gesture}), false).textContent = label;
    }
    area.append(element('p', '', '放松会主动张开手指。两个动作结束后均卸力，不持续夹持。'));
  }

  let grip;
  if (spec.gripper) {
    const row = q('.gripper');
    grip = readout(row, name + ' gripper', '%', 0, 100);
    if (hand) {
      row.querySelector('.track').remove();
      const increments = [...new Set(Object.values(caps.presets).map(p => p.grip))];
      for (const sign of [-1,1]) {
        const verb = sign < 0 ? 'Close' : 'Open';
        function full() {
          button(row, verb + ' gripper', 'gripper',
            () => ({position_pct: sign < 0 ? 0 : 100}), false).textContent = verb + ' fully';
        }
        if (sign < 0) full();
        for (const value of sign < 0 ? [...increments].reverse() : increments) {
          const b = button(row, verb + ' by ' + value + ' percentage points', 'gripper',
            () => ({delta_pct: sign * value}), false);
          b.className = 'sign';
          b.textContent = (sign < 0 ? '−' : '+') + value;
        }
        if (sign > 0) full();
      }
    } else {
      for (const sign of [-1, 1]) {
        const label = sign > 0 ? 'Gripper increase' : 'Gripper decrease';
        const b = button(row, label, 'gripper', () => ({ delta_pct: step.grip * sign }));
        b.className = 'sign';
        b.append(icon(sign > 0 ? 'plus' : 'minus'));
      }
      for (const label of ['Open', 'Close']) {
        button(row, label + ' gripper', 'gripper',
          () => ({ position_pct: label === 'Open' ? 100 : 0 }), false).textContent = label;
      }
    }
  } else {
    q('.gripper').remove();
  }

  for (const action of ['reset', 'stop']) {
    const b = q('.' + action);
    b.setAttribute('aria-label', (action === 'reset' ? 'Reset ' : 'Stop ') + name);
    b.onclick = () => {
      input.release();
      clearAction();
      api(action, { arm }).catch(notify);
    };
  }
  q('.reset').hidden = !caps.reset || caps.arms.length === 1;
  populateIcons(el);
  $('#arms').append(el);

  let enable, retry;
  if (caps.ui_control) {
    enable = element('button', 'device-enable', 'Enable');
    enable.disabled = true;
    retry = element('button', 'device-retry', 'Reconnect');
    q('.stop').before(retry, enable);
    async function device(action) {
      input.release();
      clearAction();
      enable.disabled = retry.disabled = true;
      try {
        await api('device', {arm, action});
      } catch (error) {
        notify(error);
      } finally {
        retry.disabled = false;
      }
    }
    enable.onclick = () => device(enable.dataset.action);
    retry.onclick = () => device('retry');
  }
  const controls = el.querySelectorAll('[data-op]');
  function clearAction() {
    pressed = null;
    serial++;
    action = '';
    el.querySelector('.last-step')?.classList.remove('last-step');
  }
  function update(state = {}) {
    if (!state.ready) {
      pressed = null;
      input.release();
    }
    if (enable) {
      enable.dataset.action = state.ready ? 'disable' : 'enable';
      enable.textContent = state.ready ? 'Disable' : 'Enable';
      const stoppedHand = state.reason === 'Hand stopped · Enable for joint feedback';
      enable.disabled = !stoppedHand && (!state.measured || (!state.ready && !state.reason?.endsWith('Motion disabled')));
      retry.hidden = !!state.ready;
    }
    controls.forEach(b => {
      const blocked = state.blocked_directions?.[b.dataset.joint];
      b.disabled = !state.ready || (caps.single_step && state.busy) || (blocked === Number(b.dataset.direction) && !b.classList.contains('pressing'));
    });
    q('.reset').disabled = !state.ready || Boolean(state.busy);
    const { target, measured } = state;
    axisValues.forEach((show,i) => show(target?.cartesian?.position_mm[i], measured?.cartesian?.position_mm[i]));
    const blocked = new Set([...(state.limit_joints ?? []), ...(state.blocked_joints ?? [])]);
    joints.forEach((render, i) => render(
      target?.joints_deg[i], measured?.joints_deg[i], blocked.has(i + 1), measured?.joints_deg));
    const limit = q('.status .limit');
    limit.hidden = gesturesOnly || !blocked.size;
    limit.textContent = Array.from(blocked, n => spec.joints[n - 1]?.name).join(', ') + ' limit';
    limit.title = limit.textContent;
    if (hand && blocked.size) limit.textContent = blocked.size + ' at range boundary';
    if (caps.single_step && arm === 'sg100' && blocked.size) {
      const labels = Array.from(blocked, n => 'J' + n + (state.limit_joints?.includes(n) ? ' limit' : ' blocked'));
      limit.title = limit.textContent = labels.join(', ');
    }
    rotations.forEach((render, i) => render(
      target?.cartesian?.rpy_deg[i], measured?.cartesian?.rpy_deg[i] ?? state.rpy_deg?.[i]));
    if (grip) {
      grip(target?.gripper_pct, measured?.gripper_pct, !!state.grip_limit);
      const bar = q('.track div');
      if (bar) {
        bar.style.width = Math.max(0, Math.min(target?.gripper_pct ?? 0, 100)) + '%';
        bar.classList.toggle('limit', !!state.grip_limit);
      }
    }
    const status = q('[role="status"]');
    const activity = state.holding ? 'Holding' : state.busy ? 'Moving' : '';
    const receipt = action && state.ready ? action + (pending ? ' · Sending' : '') : '';
    const message = state.reason || activity || receipt || state.message || (state.ready ? 'Ready' : 'Unavailable');
    if (message !== status.textContent) status.title = status.textContent = message;
    const position = measured?.cartesian?.position_mm ?? state.position_mm;
    let feedback = '';
    if ((station || caps.ui_control) && state.ready && target && measured) {
      const gap = Math.max(...target.joints_deg.map((v,i) => Math.abs(v-measured.joints_deg[i])));
      if (caps.single_step && arm === 'sg100') {
        feedback = state.busy ? gap.toFixed(1) + '° remaining' : '';
      } else {
        feedback = gap > .1 ? 'Max joint error ' + gap.toFixed(1) + '°' : 'Within 0.1°';
      }
      el.classList.toggle('tracking', gap > .1);
    } else if (position) {
      feedback = position.map((v, i) => 'XYZ'[i] + ' ' + Math.round(v)).join('  ') + ' mm';
    }
    if (q('output').textContent !== feedback) q('output').textContent = feedback;
  }
  return { update, clearAction, end: () => { pressed = null; input.release(); } };
}

let panels = [];
let capabilities;
const release = () => panels.forEach(panel => panel.end());
const cameras = new Cameras(release);

populateIcons(document);
populateIcons($('#camera').content);
let confirmReturn, returning = false;
function cancelReturn() {
  if (!confirmReturn) return;
  clearTimeout(confirmReturn);
  confirmReturn = null;
  $('#reset span').textContent = 'Default pose';
  $('#reset').setAttribute('aria-label', 'Default pose');
}
document.addEventListener('pointerdown', e => {
  if (!e.target.closest('#reset')) cancelReturn();
});
window.addEventListener('blur', cancelReturn);
$('#halt').onclick = () => {
  cancelReturn();
  release();
  panels.forEach(panel => panel.clearAction());
  api('stop', { arm: 'all' }).catch(notify);
};
$('#reset').onclick = async e => {
  release();
  if (!document.body.classList.contains('station')) return api('reset', {}).catch(notify);
  if (returning || !capabilities) return;
  if (capabilities.mode === 'live') {
    if (!confirmReturn) {
      $('#reset span').textContent = 'Confirm return';
      $('#reset').setAttribute('aria-label', 'Confirm return');
      confirmReturn = setTimeout(cancelReturn, 6000);
      return;
    }
    if (e.detail > 1) return;
  }
  cancelReturn();
  returning = true;
  $('#reset').disabled = true;
  panels.forEach(panel => panel.clearAction());
  try {
    await api('station/default', {confirmed:true});
  } catch (error) {
    notify(error);
  } finally {
    returning = false;
    refreshStation();
  }
};
window.addEventListener('blur', release);
window.addEventListener('pagehide', release);
document.addEventListener('visibilitychange', () => {
  if (document.hidden) {
    release();
    cameras.pause();
  }
});
document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && !e.repeat) $('#halt').click();
});

function fitStation() {
  const body = document.body;
  if (!body.classList.contains('station') ||
      !matchMedia('(max-width:900px), (max-height:590px)').matches) {
    body.style.removeProperty('zoom');
    return;
  }
  const stacked = matchMedia('(max-width:900px) and (orientation:portrait)').matches;
  const scale = Math.min(1, innerWidth / (stacked ? 490 : 970), innerHeight / (stacked ? 1010 : 620));
  body.style.zoom = scale;
  body.style.setProperty('--station-height', Math.floor(innerHeight / scale) + 'px');
}
window.addEventListener('resize', fitStation);

function initialize(caps) {
  document.body.classList.toggle('station', caps.name === 'RM65 + SG100');
  fitStation();
  document.body.classList.toggle('direct', !!caps.ui_control);
  if (caps.single_step) $('footer span').textContent = '单次点击执行 · 等待反馈 · Esc 停止并禁用所有设备';
  else if (caps.ui_control) $('footer span').textContent = 'Hold to repeat up to 1° · Larger steps run once · Esc stops all';
  $('#diagnostics').hidden = !caps.diagnostics || caps.mode === 'live';
  document.body.classList.toggle('preview', caps.name.startsWith('Preview · '));
  $('#robot-name').textContent = caps.name;
  $('#robot-name').title = caps.name;
  $('#arms').replaceChildren();
  panels = caps.arms.map((arm, i) => makePanel(arm, i, caps));
  const station = document.body.classList.contains('station');
  const simulated = station && caps.mode === 'simulator';
  document.body.classList.toggle('simulated', simulated);
  cameras.configure(caps.cameras, simulated, caps.mode === 'live');
  $('#reset').hidden = !caps.reset && !station;
  $('#reset span').textContent = station ? 'Default pose' : caps.arms.length === 1 ? 'Reset' : 'Reset all';
  $('#reset').title = station ? (caps.mode === 'live' ? 'Return arm and hand to the first enabled pose. Check clearance and release any load first.' : 'Return arm and hand to their starting pose') : '';
  $('#reset').setAttribute('aria-label', $('#reset span').textContent);
}

function showMode(label, className) {
  const mode = $('#mode');
  // Preserve browser translations while the underlying mode stays the same.
  if (mode.dataset.label === label && mode.className === className) return;
  mode.dataset.label = label;
  mode.className = className;
  mode.textContent = label;
}

function render(state) {
  if (state.mode !== capabilities.mode) throw Error('The control mode changed');
  const live = state.mode === 'live';
  const locked = capabilities.ui_control && !Object.values(state.arms).some(a => a.ready);
  const readOnly = locked || document.body.classList.contains('preview');
  showMode(readOnly ? 'Read only' : live ? 'Live control' : 'Simulator', live ? 'live' : '');
  panels.forEach((panel, i) => panel.update(state.arms[capabilities.arms[i].id]));
  const disabled = returning || !Object.values(state.arms).every(arm => arm.ready && !arm.busy);
  if ($('#reset').disabled !== disabled) $('#reset').disabled = disabled;
  if (disabled) cancelReturn();
  cameras.update(state.cameras);
}

function offline() {
  cancelReturn();
  capabilities = null;
  cameras.pause();
  const simulated = document.body.classList.contains('simulated');
  panels.forEach(panel => panel.update({ reason: simulated ? 'Simulation unavailable' : 'No connection' }));
  if ($('.hand-health')) $('.hand-health').textContent = 'Unavailable';
  $('#reset').disabled = true;
  showMode(simulated ? 'Simulation unavailable' : 'Disconnected', 'offline');
}

let timer, polling = false, requested = false;
function refreshStation() {
  if (polling) { requested = true; return; }
  clearTimeout(timer);
  poll();
}

async function poll() {
  polling = true;
  try {
    if (!capabilities) {
      capabilities = await api('capabilities');
      initialize(capabilities);
    }
    const health = $('.hand-health');
    const state = await api(health ? 'station' : 'state');
    if (health) {
      const info = state.hand;
      if (state.mode === 'live' && !document.hidden) await api('hand/heartbeat', {});
      for (const b of document.querySelectorAll('[data-source]')) {
        b.setAttribute('aria-pressed', String(info.source === b.dataset.source));
      }
      const enable = $('.enable-hardware');
      if (enable) enable.hidden = info.enabled;
      const status = state.mode === 'simulator' ? 'Simulated' : info.enabled ? 'Connected' : 'Read only';
      health.textContent = info.fault || status +
        ' · ' + info.age_ms + ' ms';
      health.title = health.textContent;
      health.classList.toggle('limit', Boolean(info.fault));
    }
    render(state);
  } catch (error) {
    if (capabilities) console.warn(error.message);
    offline();
  }
  polling = false;
  timer = setTimeout(poll, !capabilities ? 950 : requested ? 0 :
    (document.body.classList.contains('station') || capabilities.ui_control) && !document.hidden ? 65 : 150);
  requested = false;
}
poll();
async function pollSdk() { const el = document.querySelector('#sg100-status'); try { const response = await fetch('/api/sg100-sdk', {cache: 'no-store'}); if (!response.ok) throw new Error('unavailable'); const data = await response.json(); el.textContent = data.status === 'sample' ? JSON.stringify(data, null, 2) : data.status; } catch (_) { el.textContent = 'unavailable'; } finally { setTimeout(pollSdk, 1000); } }
pollSdk();
async function pollRealmanSdk() { const el = document.querySelector('#realman-status'); try { const response = await fetch('/api/realman-sdk', {cache: 'no-store'}); if (!response.ok) throw new Error('unavailable'); const data = await response.json(); el.textContent = data.status === 'sample' ? JSON.stringify(data.state, null, 2) : data.status; } catch (error) { el.textContent = 'unavailable'; } finally { setTimeout(pollRealmanSdk, 1000); } }
pollRealmanSdk();