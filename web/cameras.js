import { inspectDepth } from './depth.js';

// Leave browser connections available for state, stop, and control requests.
const pageSize = 3;
const $ = selector => document.querySelector(selector);

export class Cameras {
  constructor(release) {
    this.views = [];
    this.release = release;
    this.dialog = $('dialog');
    this.dialog.onclose = () => {
      clearInterval(this.timer);
      this.dispose?.();
      this.expanded = null;
    };
    this.dialog.onclick = e => { if (e.target === this.dialog) this.dialog.close(); };
    $('#close').onclick = () => this.dialog.close();
    $('#prev').onclick = () => this.page(this.start - pageSize);
    $('#next').onclick = () => this.page(this.start + pageSize);
  }

  configure(cameras, simulated = false) {
    this.simulated = simulated;
    this.cameras = simulated ? cameras.map(camera => ({
      ...camera, name: 'Simulated · ' + (camera.id === 'overview' ? 'MuJoCo' : camera.name),
    })) : cameras;
    $('#cameras').hidden = !cameras.length;
    $('#pages').hidden = cameras.length <= pageSize;
    this.page(0);
  }

  page(start) {
    this.pause();
    this.start = start;
    const count = this.cameras.length;
    $('#prev').disabled = start === 0;
    $('#next').disabled = start + pageSize >= count;
    $('#pages output').textContent = (start + 1) + '–' + Math.min(start + pageSize, count) + ' / ' + count;
    this.views = this.cameras.slice(start, start + pageSize).map(({ id, name, depth }) => {
      const button = $('#camera').content.firstElementChild.cloneNode(true);
      if (this.simulated) button.querySelector('.cam-label svg')?.remove();
      const img = button.querySelector('img');
      button.querySelector('.cam-label span').textContent = name;
      button.setAttribute('aria-label', 'Enlarge ' + name);
      button.onclick = () => {
        if (img.naturalWidth && !button.classList.contains('waiting')) this.expand(img, name, id, depth);
      };
      img.onerror = () => {
        img.removeAttribute('src');
        button.classList.add('waiting');
      };
      return { button, img, id, depth };
    });
    $('.views').replaceChildren(...this.views.map(v => v.button));
  }

  update(state) {
    if (document.hidden) return;
    for (const { button, img, id, depth } of this.views) {
      const info = state[id];
      const frame = document.body.classList.contains('station') ? '#' + info?.sequence + ' · ' : '';
      button.querySelector('.fps').textContent = info?.ok ? frame + (depth && info.depth ? 'Depth · ' : '') + Math.round(info.fps) + ' FPS' : this.simulated ? 'Waiting' : 'Offline';
      button.classList.toggle('waiting', !info?.ok);
      if (!info?.ok) {
        img.removeAttribute('src');
        if (this.expanded === img) this.dialog.close();
      } else if (!img.hasAttribute('src')) {
        img.src = '/api/camera/' + encodeURIComponent(id) + '/stream';
      }
    }
  }

  pause() {
    this.dialog.close();
    for (const { img, button } of this.views) {
      img.removeAttribute('src');
      button.classList.add('waiting');
      button.querySelector('.fps').textContent = this.simulated ? 'Paused' : 'Offline';
    }
  }

  expand(img, name, id, depth) {
    this.release();
    this.expanded = img;
    $('#view-title').textContent = name;
    const canvas = $('#enlarged');
    const context = canvas.getContext('2d');
    // Reuse the displayed stream at its original resolution.
    const draw = () => {
      if (!img.naturalWidth || !this.dialog.open || canvas.hidden) return;
      if (canvas.width !== img.naturalWidth) canvas.width = img.naturalWidth;
      if (canvas.height !== img.naturalHeight) canvas.height = img.naturalHeight;
      context.drawImage(img, 0, 0);
    };
    this.dialog.showModal();
    this.dispose = inspectDepth(depth ? id : null);
    draw();
    this.timer = setInterval(draw, 50);
  }
}
