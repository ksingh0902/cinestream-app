// @vitest-environment jsdom
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { applyTvFocus, findInitialVisibleTarget } from '../useTVNav';

function mockRect(el: HTMLElement, rect: Partial<DOMRect>) {
  const full = {
    top: 0,
    left: 0,
    right: 200,
    bottom: 200,
    width: 200,
    height: 200,
    x: 0,
    y: 0,
    toJSON: () => ({}),
    ...rect,
  } as DOMRect;
  Object.defineProperty(el, 'getBoundingClientRect', {
    configurable: true,
    value: () => full,
  });
  Object.defineProperty(el, 'offsetWidth', { configurable: true, value: full.width });
  Object.defineProperty(el, 'offsetHeight', { configurable: true, value: full.height });
}

describe('useTVNav Home focus & separated minimal scroll fixes', () => {
  beforeEach(() => {
    document.body.innerHTML = '';
    Object.defineProperty(window, 'innerHeight', { configurable: true, value: 900 });
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1440 });
    Object.defineProperty(window, 'scrollY', { configurable: true, value: 0 });
    window.scrollBy = vi.fn();
  });

  // --- Bug 1 tests (preserved) ---
  it('prefers visible <main> content card over earlier-in-DOM sticky navbar tab', () => {
    document.body.innerHTML = `
      <header class="main-header" style="position: sticky; top: 0;">
        <button class="category-tab active">All Titles</button>
      </header>
      <main>
        <div class="discovery-row-track">
          <div class="content-card" tabindex="0">Recently Added Card</div>
        </div>
      </main>
    `;
    const header = document.querySelector<HTMLElement>('.main-header')!;
    const navTab = document.querySelector<HTMLElement>('.category-tab.active')!;
    const card = document.querySelector<HTMLElement>('.content-card')!;

    mockRect(header, { top: 0, bottom: 80, height: 80, width: 1440 });
    mockRect(navTab, { top: 20, bottom: 60, height: 40, width: 100 });
    mockRect(card, { top: 150, bottom: 420, height: 270, width: 192 });

    expect(findInitialVisibleTarget()).toBe(card);
  });

  it('prefers Continue Watching card when present on Home', () => {
    document.body.innerHTML = `
      <header class="main-header" style="position: sticky; top: 0;">
        <button class="category-tab active">All Titles</button>
      </header>
      <main>
        <div class="cw-carousel">
          <div class="cw-card" tabindex="0">Continue Card</div>
        </div>
        <div class="discovery-row-track">
          <div class="content-card" tabindex="0">Recently Added Card</div>
        </div>
      </main>
    `;
    const header = document.querySelector<HTMLElement>('.main-header')!;
    const cwCard = document.querySelector<HTMLElement>('.cw-card')!;
    const contentCard = document.querySelector<HTMLElement>('.content-card')!;

    mockRect(header, { top: 0, bottom: 80, height: 80, width: 1440 });
    mockRect(cwCard, { top: 120, bottom: 300, height: 180, width: 280 });
    mockRect(contentCard, { top: 360, bottom: 630, height: 270, width: 192 });

    expect(findInitialVisibleTarget()).toBe(cwCard);
  });

  it('never falls back to sticky navbar tab when scrolled down with no visible cards', () => {
    Object.defineProperty(window, 'scrollY', { configurable: true, value: 450 });
    document.body.innerHTML = `
      <header class="main-header" style="position: sticky; top: 0;">
        <button class="category-tab active">All Titles</button>
      </header>
      <main></main>
    `;
    const header = document.querySelector<HTMLElement>('.main-header')!;
    const navTab = document.querySelector<HTMLElement>('.category-tab.active')!;
    mockRect(header, { top: 0, bottom: 80, height: 80, width: 1440 });
    mockRect(navTab, { top: 20, bottom: 60, height: 40, width: 100 });

    expect(findInitialVisibleTarget()).toBeNull();
  });

  it('prefers Play / Back buttons on detail routes', () => {
    document.body.innerHTML = `
      <header class="main-header" style="position: sticky; top: 0;">
        <button class="category-tab active">All Titles</button>
      </header>
      <main>
        <button class="btn-nav-back">Back</button>
        <button class="btn-play-large">Play</button>
        <div class="content-card" tabindex="0">Related</div>
      </main>
    `;
    const header = document.querySelector<HTMLElement>('.main-header')!;
    const backBtn = document.querySelector<HTMLElement>('.btn-nav-back')!;
    const playBtn = document.querySelector<HTMLElement>('.btn-play-large')!;
    const card = document.querySelector<HTMLElement>('.content-card')!;

    mockRect(header, { top: 0, bottom: 80, height: 80, width: 1440 });
    mockRect(backBtn, { top: 100, bottom: 140, height: 40, width: 90 });
    mockRect(playBtn, { top: 220, bottom: 270, height: 50, width: 160 });
    mockRect(card, { top: 500, bottom: 770, height: 270, width: 192 });

    expect(findInitialVisibleTarget()).toBe(playBtn);
  });

  // --- Bug 2 tests (separated minimal scroll) ---
  it('causes zero vertical and zero horizontal scrolling for a fully visible card', () => {
    document.body.innerHTML = `
      <header class="main-header" style="position: sticky; top: 0;"></header>
      <main>
        <div class="discovery-row-track">
          <div class="content-card" tabindex="0">Visible Card</div>
        </div>
      </main>
    `;
    const header = document.querySelector<HTMLElement>('.main-header')!;
    const row = document.querySelector<HTMLElement>('.discovery-row-track')!;
    const card = document.querySelector<HTMLElement>('.content-card')!;

    mockRect(header, { top: 0, bottom: 80, height: 80, width: 1440 });
    mockRect(row, { top: 150, bottom: 420, left: 40, right: 1400, width: 1360, height: 270 });
    mockRect(card, { top: 150, bottom: 420, left: 100, right: 292, width: 192, height: 270 });

    row.scrollBy = vi.fn();
    card.scrollIntoView = vi.fn();

    applyTvFocus(card);

    expect(window.scrollBy).not.toHaveBeenCalled();
    expect(row.scrollBy).not.toHaveBeenCalled();
    expect(card.scrollIntoView).not.toHaveBeenCalled();
  });

  it('applies only minimum upward vertical delta to clear sticky header and never calls scrollIntoView', () => {
    document.body.innerHTML = `
      <header class="main-header" style="position: sticky; top: 0;"></header>
      <main>
        <div class="discovery-row-track">
          <div class="content-card" tabindex="0">Top Clipped Card</div>
        </div>
      </main>
    `;
    const header = document.querySelector<HTMLElement>('.main-header')!;
    const row = document.querySelector<HTMLElement>('.discovery-row-track')!;
    const card = document.querySelector<HTMLElement>('.content-card')!;

    mockRect(header, { top: 0, bottom: 80, height: 80, width: 1440 });
    mockRect(row, { top: 50, bottom: 320, left: 40, right: 1400, width: 1360, height: 270 });
    mockRect(card, { top: 50, bottom: 320, left: 100, right: 292, width: 192, height: 270 });

    row.scrollBy = vi.fn();
    card.scrollIntoView = vi.fn();

    applyTvFocus(card);

    // Header (80) + 12 = 92; rect.top (50) - 92 = -42
    expect(window.scrollBy).toHaveBeenCalledTimes(1);
    expect(window.scrollBy).toHaveBeenCalledWith({ top: -42, left: 0, behavior: 'auto' });
    expect(row.scrollBy).not.toHaveBeenCalled();
    expect(card.scrollIntoView).not.toHaveBeenCalled();
  });

  it('applies only minimum downward vertical delta when clipped below viewport', () => {
    document.body.innerHTML = `
      <header class="main-header" style="position: sticky; top: 0;"></header>
      <main>
        <div class="discovery-row-track">
          <div class="content-card" tabindex="0">Bottom Clipped Card</div>
        </div>
      </main>
    `;
    const header = document.querySelector<HTMLElement>('.main-header')!;
    const row = document.querySelector<HTMLElement>('.discovery-row-track')!;
    const card = document.querySelector<HTMLElement>('.content-card')!;

    mockRect(header, { top: 0, bottom: 80, height: 80, width: 1440 });
    mockRect(row, { top: 700, bottom: 970, left: 40, right: 1400, width: 1360, height: 270 });
    mockRect(card, { top: 700, bottom: 970, left: 100, right: 292, width: 192, height: 270 });

    row.scrollBy = vi.fn();
    card.scrollIntoView = vi.fn();

    applyTvFocus(card);

    // innerHeight (900) - 16 = 884; rect.bottom (970) - 884 = 86
    expect(window.scrollBy).toHaveBeenCalledTimes(1);
    expect(window.scrollBy).toHaveBeenCalledWith({ top: 86, left: 0, behavior: 'auto' });
    expect(row.scrollBy).not.toHaveBeenCalled();
    expect(card.scrollIntoView).not.toHaveBeenCalled();
  });

  it('scrolls only the row container when a card is clipped horizontally without altering window scroll', () => {
    document.body.innerHTML = `
      <header class="main-header" style="position: sticky; top: 0;"></header>
      <main>
        <div class="discovery-row-track">
          <div class="content-card" id="right-clipped" tabindex="0">Right</div>
          <div class="content-card" id="left-clipped" tabindex="0">Left</div>
        </div>
      </main>
    `;
    const header = document.querySelector<HTMLElement>('.main-header')!;
    const row = document.querySelector<HTMLElement>('.discovery-row-track')!;
    const rightCard = document.querySelector<HTMLElement>('#right-clipped')!;
    const leftCard = document.querySelector<HTMLElement>('#left-clipped')!;

    mockRect(header, { top: 0, bottom: 80, height: 80, width: 1440 });
    mockRect(row, { top: 200, bottom: 470, left: 40, right: 1400, width: 1360, height: 270 });
    mockRect(rightCard, { top: 200, bottom: 470, left: 1300, right: 1492, width: 192, height: 270 });
    mockRect(leftCard, { top: 200, bottom: 470, left: 10, right: 202, width: 192, height: 270 });

    row.scrollBy = vi.fn();
    rightCard.scrollIntoView = vi.fn();
    leftCard.scrollIntoView = vi.fn();

    applyTvFocus(rightCard);
    // rowRect.right (1400) - 8 = 1392; 1492 - 1392 = +100
    expect(row.scrollBy).toHaveBeenCalledWith({ left: 100, top: 0, behavior: 'auto' });
    expect(window.scrollBy).not.toHaveBeenCalled();
    expect(rightCard.scrollIntoView).not.toHaveBeenCalled();

    applyTvFocus(leftCard);
    // rowRect.left (40) + 8 = 48; 10 - 48 = -38
    expect(row.scrollBy).toHaveBeenCalledWith({ left: -38, top: 0, behavior: 'auto' });
    expect(window.scrollBy).not.toHaveBeenCalled();
    expect(leftCard.scrollIntoView).not.toHaveBeenCalled();
  });

  it('does not scroll the page when focusing a sticky header tab', () => {
    document.body.innerHTML = `
      <header class="main-header" style="position: sticky; top: 0;">
        <button class="category-tab active">All Titles</button>
      </header>
      <main></main>
    `;
    const header = document.querySelector<HTMLElement>('.main-header')!;
    const navTab = document.querySelector<HTMLElement>('.category-tab.active')!;
    mockRect(header, { top: 0, bottom: 80, height: 80, width: 1440 });
    mockRect(navTab, { top: 20, bottom: 60, height: 40, width: 100 });
    navTab.scrollIntoView = vi.fn();

    applyTvFocus(navTab);

    expect(navTab.scrollIntoView).not.toHaveBeenCalled();
    expect(window.scrollBy).not.toHaveBeenCalled();
  });

  it('uses immediate auto scroll so repeated ArrowUp/ArrowDown calls never accumulate competing smooth scrolls', () => {
    document.body.innerHTML = `
      <header class="main-header" style="position: sticky; top: 0;"></header>
      <main>
        <div class="cw-carousel">
          <div class="cw-card" id="c1" tabindex="0">C1</div>
          <div class="cw-card" id="c2" tabindex="0">C2</div>
        </div>
      </main>
    `;
    const header = document.querySelector<HTMLElement>('.main-header')!;
    const row = document.querySelector<HTMLElement>('.cw-carousel')!;
    const c1 = document.querySelector<HTMLElement>('#c1')!;
    const c2 = document.querySelector<HTMLElement>('#c2')!;

    mockRect(header, { top: 0, bottom: 80, height: 80, width: 1440 });
    mockRect(row, { top: 600, bottom: 920, left: 40, right: 1400, width: 1360, height: 320 });
    mockRect(c1, { top: 700, bottom: 960, left: 100, right: 380, width: 280, height: 260 });
    mockRect(c2, { top: 50, bottom: 310, left: 100, right: 380, width: 280, height: 260 });

    row.scrollBy = vi.fn();
    c1.scrollIntoView = vi.fn();
    c2.scrollIntoView = vi.fn();

    applyTvFocus(c1);
    applyTvFocus(c2);

    expect(window.scrollBy).toHaveBeenNthCalledWith(1, { top: 76, left: 0, behavior: 'auto' });
    expect(window.scrollBy).toHaveBeenNthCalledWith(2, { top: -42, left: 0, behavior: 'auto' });
    expect(c1.scrollIntoView).not.toHaveBeenCalled();
    expect(c2.scrollIntoView).not.toHaveBeenCalled();
  });
});
