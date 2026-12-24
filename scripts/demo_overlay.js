// Injected into every page of the demo recording (scripts/record_demo.py).
// The page lives in a zoomed "stage" above a caption strip, so a caption never covers a
// button or the sticky save bar. translateZ makes the stage the containing block of the
// page's fixed elements, so they stay inside it. ZOOM, WIDTH, HEIGHT and STRIP are
// replaced by the script.
(() => {
  const zoom = ZOOM, width = WIDTH, height = HEIGHT, strip = STRIP;
  const install = () => {
    if (document.getElementById('demo-caption')) return;
    const css = document.createElement('style');
    css.textContent = `
      html, body { margin: 0 !important; overflow: hidden !important; height: 100%; }
      #demo-stage { position: fixed; left: 0; top: 0; overflow: auto; zoom: ${zoom};
        width: ${width / zoom}px; height: ${(height - strip) / zoom}px;
        transform: translateZ(0); background: Canvas; }
      #demo-caption { position: fixed; left: 0; bottom: 0; width: ${width}px;
        height: ${strip}px; box-sizing: border-box; z-index: 2147483647; padding: 0 80px;
        display: flex; align-items: center; justify-content: center; background: #111827;
        color: #fff; font: 600 30px/1.3 system-ui, sans-serif; text-align: center; }
      #demo-cursor { position: fixed; z-index: 2147483647; width: 24px; height: 24px;
        margin: -12px 0 0 -12px; pointer-events: none; border-radius: 50%;
        background: rgba(234, 88, 12, .85); border: 2px solid #fff;
        box-shadow: 0 0 0 2px rgba(0,0,0,.35); }`;
    document.head.appendChild(css);
    const stage = document.createElement('div');
    stage.id = 'demo-stage';
    while (document.body.firstChild) stage.appendChild(document.body.firstChild);
    document.body.appendChild(stage);
    const caption = document.createElement('div');
    caption.id = 'demo-caption';
    caption.textContent = sessionStorage.getItem('demoCaption') || '';
    document.body.appendChild(caption);
    const cursor = document.createElement('div');
    cursor.id = 'demo-cursor';
    const [x, y] = (sessionStorage.getItem('demoCursor') || '-100,-100').split(',');
    cursor.style.left = x + 'px';
    cursor.style.top = y + 'px';
    document.body.appendChild(cursor);
    document.addEventListener('mousemove', (e) => {
      cursor.style.left = e.clientX + 'px';
      cursor.style.top = e.clientY + 'px';
      sessionStorage.setItem('demoCursor', e.clientX + ',' + e.clientY);
    }, true);
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', install);
  else install();
})();
