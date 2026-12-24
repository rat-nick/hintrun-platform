// Injected into every page of the promo recording (scripts/record_promo.py).
// Same zoomed stage and caption strip as demo_overlay.js, plus an arrow cursor with a
// ring on each click, a highlight ring for an element, and full-frame cards.
// __ZOOM__, __WIDTH__, __HEIGHT__ and __STRIP__ are replaced by the script.
(() => {
  const zoom = __ZOOM__, width = __WIDTH__, height = __HEIGHT__, strip = __STRIP__;
  const arrow = "url(\"data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' width='32' height='40' viewBox='0 0 32 40'><path d='M3 2 L3 30 L10 24 L15 36 L20 34 L15 22 L25 22 Z' fill='white' stroke='black' stroke-width='2.5' stroke-linejoin='round'/></svg>\")";
  const install = () => {
    if (document.getElementById('demo-caption')) return;
    const css = document.createElement('style');
    css.textContent = `
      html, body { margin: 0 !important; overflow: hidden !important; height: 100%; }
      #demo-stage { position: fixed; left: 0; top: 0; overflow: auto; zoom: ${zoom};
        width: ${width / zoom}px; height: ${(height - strip) / zoom}px;
        transform: translateZ(0); background: Canvas; }
      #demo-caption { position: fixed; left: 0; bottom: 0; width: ${width}px;
        height: ${strip}px; box-sizing: border-box; z-index: 2147483600; padding: 0 80px;
        display: flex; align-items: center; justify-content: center; background: #111827;
        color: #fff; font: 600 32px/1.3 system-ui, sans-serif; text-align: center; }
      #promo-cursor { position: fixed; z-index: 2147483647; width: 32px; height: 40px;
        pointer-events: none; background: ${arrow} no-repeat; filter: drop-shadow(0 2px 3px rgba(0,0,0,.4)); }
      .promo-carded #promo-cursor { display: none; }
      .promo-click { position: fixed; z-index: 2147483646; width: 56px; height: 56px;
        margin: -28px 0 0 -28px; border-radius: 50%; pointer-events: none;
        border: 5px solid #ea580c; animation: promo-click .7s ease-out forwards; }
      @keyframes promo-click { from { transform: scale(.3); opacity: 1; }
        to { transform: scale(1.4); opacity: 0; } }
      /* The app places this drag handle from viewport coordinates, which the zoomed stage
         shifts: it would draw a stray line across the editor. */
      .hr-divider { display: none !important; }
      .promo-ring { outline: 6px solid #ea580c !important; outline-offset: -3px;
        border-radius: 10px; animation: promo-pulse 1.1s ease-in-out infinite; }
      @keyframes promo-pulse { 50% { outline-color: rgba(234, 88, 12, .45); } }
      /* Outside the box: a table's sticky first column would paint over an inner ring. */
      .promo-ring--outside { outline-offset: 4px; }
      #promo-card { position: fixed; left: 0; top: 0; width: ${width}px; height: ${height}px;
        z-index: 2147483640; box-sizing: border-box; padding: 0 160px; background: #0f172a;
        color: #fff; display: flex; flex-direction: column; align-items: center;
        justify-content: center; text-align: center; font-family: system-ui, sans-serif; }
      #promo-card h1 { margin: 0 0 48px; font-size: 120px; line-height: 1.1; letter-spacing: -2px; }
      #promo-card p { margin: 0; max-width: 1400px; font-size: 40px; line-height: 1.4; color: #cbd5e1; }
      #promo-card .cols { display: flex; gap: 120px; text-align: left; margin-top: 24px; }
      #promo-card .cols div { flex: 1; }
      #promo-card h2 { margin: 0 0 24px; font-size: 44px; color: #fb923c; }
      #promo-card ul { margin: 0; padding-left: 36px; font-size: 34px; line-height: 1.5; color: #e2e8f0; }
      #promo-card li { margin-bottom: 16px; }`;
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
    cursor.id = 'promo-cursor';
    const [x, y] = (sessionStorage.getItem('demoCursor') || '-100,-100').split(',');
    cursor.style.left = x + 'px';
    cursor.style.top = y + 'px';
    document.body.appendChild(cursor);
    document.addEventListener('mousemove', (e) => {
      cursor.style.left = e.clientX + 'px';
      cursor.style.top = e.clientY + 'px';
      sessionStorage.setItem('demoCursor', e.clientX + ',' + e.clientY);
    }, true);
    document.addEventListener('mousedown', (e) => {
      const ring = document.createElement('div');
      ring.className = 'promo-click';
      ring.style.left = e.clientX + 'px';
      ring.style.top = e.clientY + 'px';
      document.body.appendChild(ring);
      setTimeout(() => ring.remove(), 800);
    }, true);
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', install);
  else install();

  // Called from the script with page.evaluate.
  window.__promoCard = (html) => {
    let card = document.getElementById('promo-card');
    if (!card) {
      card = document.createElement('div');
      card.id = 'promo-card';
      document.body.appendChild(card);
    }
    card.innerHTML = html;
    document.body.classList.add('promo-carded');
  };
  window.__promoCardHide = () => {
    const card = document.getElementById('promo-card');
    if (card) card.remove();
    document.body.classList.remove('promo-carded');
  };
  window.__promoRing = (selector, outside) => {
    const el = document.querySelector(selector);
    if (el) el.classList.add('promo-ring');
    if (el && outside) el.classList.add('promo-ring--outside');
  };
  window.__promoRingClear = () => {
    document.querySelectorAll('.promo-ring').forEach((el) => el.classList.remove('promo-ring', 'promo-ring--outside'));
  };
})();
