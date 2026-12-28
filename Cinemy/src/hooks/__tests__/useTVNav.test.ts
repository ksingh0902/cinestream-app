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

describe('useTVNav Home focus & minimal scroll fixes', () => {
  beforeEach(() => {
    document.body.innerHTML = '';
    Object.defineProperty(window, 'innerHeight', { configurable: true, value: 900 });
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1440 });
    Object.defineProperty(window, 'scrollY', { configurable: true, value: 0 });
    window.scrollBy = vi.fn();
  });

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

  it('uses minimal nearest scrolling instead of centering', () => {
    document.body.innerHTML = `
      <header class="main-header" style="position: sticky; top: 0;"></header>
      <main>
        <div class="discovery-row-track">
          <div class="content-card" tabindex="0">Card</div>
        </div>
      </main>
    `;
    const header = document.querySelector<HTMLElement>('.main-header')!;
    const card = document.querySelector<HTMLElement>('.content-card')!;
    mockRect(header, { top: 0, bottom: 80, height: 80, width: 1440 });
    mockRect(card, { top: 700, bottom: 970, height: 270, width: 192 });
    const scrollSpy = vi.fn();
    card.scrollIntoView = scrollSpy;

    applyTvFocus(card);

    expect(scrollSpy).toHaveBeenCalledWith({
      block: 'nearest',
      inline: 'nearest',
      behavior: 'smooth',
    });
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
    const scrollSpy = vi.fn();
    navTab.scrollIntoView = scrollSpy;

    applyTvFocus(navTab);

    expect(scrollSpy).not.toHaveBeenCalled();
    expect(window.scrollBy).not.toHaveBeenCalled();
  });

  it('scrolls just enough to clear the sticky header when target top is clipped behind it', () => {
    document.body.innerHTML = `
      <header class="main-header" style="position: sticky; top: 0;"></header>
      <main>
        <div class="discovery-row-track">
          <div class="content-card" tabindex="0">Card</div>
        </div>
      </main>
    `;
    const header = document.querySelector<HTMLElement>('.main-header')!;
    const card = document.querySelector<HTMLElement>('.content-card')!;
    mockRect(header, { top: 0, bottom: 80, height: 80, width: 1440 });
    mockRect(card, { top: 50, bottom: 320, height: 270, width: 192 });
    card.scrollIntoView = vi.fn();

    applyTvFocus(card);

    // Header (80) + clearance (12) = 92; rect.top (50) - 92 = -42
    expect(window.scrollBy).toHaveBeenCalledWith({
      top: -42,
      left: 0,
      behavior: 'smooth',
    });
  });
});
