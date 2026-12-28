import { useEffect, useRef } from 'react';

export type Direction = 'up' | 'down' | 'left' | 'right';

const FOCUSABLE_SELECTOR = [
  'button:not([disabled])',
  '[tabindex]:not([tabindex="-1"])',
  'a[href]',
  'input:not([disabled])',
  'select:not([disabled])',
  'textarea:not([disabled])',
].join(', ');

/**
 * Checks whether an element is visible and eligible for TV navigation.
 */
function isElementVisible(el: HTMLElement): boolean {
  if (!el || el.offsetParent === null && el.offsetWidth === 0 && el.offsetHeight === 0) {
    return false;
  }
  const style = window.getComputedStyle(el);
  if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') {
    return false;
  }
  const rect = el.getBoundingClientRect();
  return rect.width > 0 && rect.height > 0;
}

/**
 * Calculates spatial distance between the current active element and a candidate.
 * Applies directional penalties so elements strictly in the target direction are preferred.
 */
export function getSpatialFocusTarget(
  currentEl: HTMLElement,
  direction: Direction,
  scope?: HTMLElement
): HTMLElement | null {
  const root = scope || document.body;
  const rawCandidates = Array.from(root.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR));
  const currentRect = currentEl.getBoundingClientRect();

  const cX = currentRect.left + currentRect.width / 2;
  const cY = currentRect.top + currentRect.height / 2;

  let bestTarget: HTMLElement | null = null;
  let minScore = Infinity;

  for (const candidate of rawCandidates) {
    if (candidate === currentEl || !isElementVisible(candidate)) {
      continue;
    }

    // Do not escape modal bounds if current element is inside a modal/overlay
    const activeOverlay = currentEl.closest<HTMLElement>('.prod-player-overlay, .modal-backdrop, [role="dialog"]');
    if (activeOverlay && !activeOverlay.contains(candidate)) {
      continue;
    }

    const tRect = candidate.getBoundingClientRect();
    const tX = tRect.left + tRect.width / 2;
    const tY = tRect.top + tRect.height / 2;

    const dx = tX - cX;
    const dy = tY - cY;

    // Check directional validity
    let isDirectionValid = false;
    let primaryDist = 0;
    let secondaryDist = 0;

    const tolX = Math.min(4, currentRect.width * 0.25);
    const tolY = Math.min(4, currentRect.height * 0.25);

    switch (direction) {
      case 'left':
        // Candidate must be strictly to the left (never match same-column vertical siblings)
        isDirectionValid = dx < -4 && (tRect.right <= currentRect.left + tolX || Math.abs(dx) >= Math.abs(dy));
        primaryDist = Math.abs(dx);
        secondaryDist = Math.abs(dy);
        break;
      case 'right':
        // Candidate must be strictly to the right (never match same-column vertical siblings)
        isDirectionValid = dx > 4 && (tRect.left >= currentRect.right - tolX || Math.abs(dx) >= Math.abs(dy));
        primaryDist = Math.abs(dx);
        secondaryDist = Math.abs(dy);
        break;
      case 'up':
        // Candidate must be strictly above (never match same-row horizontal siblings like 8px hero dots)
        isDirectionValid = dy < -4 && (tRect.bottom <= currentRect.top + tolY || Math.abs(dy) >= Math.abs(dx));
        primaryDist = Math.abs(dy);
        secondaryDist = Math.abs(dx);
        break;
      case 'down':
        // Candidate must be strictly below (never match same-row horizontal siblings like 8px hero dots)
        isDirectionValid = dy > 4 && (tRect.top >= currentRect.bottom - tolY || Math.abs(dy) >= Math.abs(dx));
        primaryDist = Math.abs(dy);
        secondaryDist = Math.abs(dx);
        break;
    }

    if (!isDirectionValid) continue;

    // Score: weighted sum of primary axis + secondary axis
    // Heavily penalize secondary axis misalignment
    const score = primaryDist + secondaryDist * 2.2;

    if (score < minScore) {
      minScore = score;
      bestTarget = candidate;
    }
  }

  return bestTarget;
}

export const TV_FOCUSED_CLASS = 'tv-remote-focused';

const HEADER_FALLBACK_SELECTORS = ['.category-tab.active', '.category-tab'] as const;
const DETAIL_PRIORITY_SELECTORS = ['.btn-play-large', '.btn-nav-back', '.content-card', '.cw-card'] as const;
const HOME_PRIORITY_SELECTORS = ['.cw-card', '.content-card', '.btn-play-large', '.btn-nav-back'] as const;

/**
 * Measure the live sticky/fixed header height so minimal scrolling clears it accurately.
 */
export function getStickyHeaderHeight(): number {
  if (typeof document === 'undefined' || typeof window === 'undefined') return 0;
  const header = document.querySelector<HTMLElement>('.main-header');
  if (!header) return 0;
  const style = window.getComputedStyle(header);
  if (style.position !== 'sticky' && style.position !== 'fixed') return 0;
  const rect = header.getBoundingClientRect();
  return rect.height > 0 ? Math.ceil(rect.height) : 0;
}

function isElementInViewport(el: HTMLElement, topInset: number): boolean {
  if (!isElementVisible(el) || typeof window === 'undefined') return false;
  const rect = el.getBoundingClientRect();
  const vh = window.innerHeight || document.documentElement.clientHeight || 0;
  const vw = window.innerWidth || document.documentElement.clientWidth || 0;
  if (vh <= 0 || vw <= 0) return false;
  return rect.bottom > topInset && rect.top < vh && rect.right > 0 && rect.left < vw;
}

/**
 * Remove TV-remote visual focus marker from any previously focused element.
 */
export function clearTvFocus(): void {
  if (typeof document === 'undefined') return;
  document.querySelectorAll<HTMLElement>(`.${TV_FOCUSED_CLASS}`).forEach((el) => {
    el.classList.remove(TV_FOCUSED_CLASS);
  });
}

/**
 * Focus a target element for TV/remote navigation, apply a visible focus ring
 * (independent of browser :focus-visible untrusted-event heuristics), and apply
 * minimal, separated single-axis scrolling without `scrollIntoView()`:
 * - Vertical: `window.scrollBy` only when clipped above header clearance or below viewport.
 * - Horizontal: row container `scrollBy` only when clipped inside `.discovery-row-track` / `.cw-carousel`.
 * Uses `behavior: 'auto'` to override CSS `scroll-behavior: smooth` and prevent
 * overlapping animations / stale bounding rects during rapid repeated key presses.
 */
export function applyTvFocus(target: HTMLElement): void {
  clearTvFocus();
  target.classList.add(TV_FOCUSED_CLASS);
  if (typeof target.focus === 'function') {
    try {
      target.focus({ preventScroll: true });
    } catch {
      target.focus();
    }
  }

  // Sticky header elements are already pinned on screen; never scroll the page for them
  if (target.closest?.('.main-header') || typeof target.getBoundingClientRect !== 'function') {
    return;
  }

  const rect = target.getBoundingClientRect();
  if (rect.width <= 0 || rect.height <= 0) {
    return;
  }

  // 1. Vertical scrolling — window only
  if (typeof window !== 'undefined' && typeof window.scrollBy === 'function') {
    const vh = window.innerHeight || document.documentElement.clientHeight || 0;
    if (vh > 0) {
      const headerBottom = getStickyHeaderHeight();
      const clearance = headerBottom + 12;
      const bottomLimit = vh - 16;

      let verticalDelta = 0;
      if (rect.top < clearance) {
        verticalDelta = rect.top - clearance;
      } else if (rect.bottom > bottomLimit) {
        verticalDelta = rect.bottom - bottomLimit;
      }

      if (verticalDelta !== 0) {
        window.scrollBy({ top: verticalDelta, left: 0, behavior: 'auto' });
      }
    }
  }

  // 2. Horizontal scrolling — enclosing row container only
  const rowContainer = target.closest?.<HTMLElement>('.discovery-row-track, .cw-carousel');
  if (
    rowContainer &&
    typeof rowContainer.getBoundingClientRect === 'function' &&
    typeof rowContainer.scrollBy === 'function'
  ) {
    const rowRect = rowContainer.getBoundingClientRect();
    const edgePad = 8;
    let horizontalDelta = 0;
    if (rect.left < rowRect.left + edgePad) {
      horizontalDelta = rect.left - (rowRect.left + edgePad);
    } else if (rect.right > rowRect.right - edgePad) {
      horizontalDelta = rect.right - (rowRect.right - edgePad);
    }
    if (horizontalDelta !== 0) {
      rowContainer.scrollBy({ left: horizontalDelta, top: 0, behavior: 'auto' });
    }
  }
}

/**
 * Explicit, route-aware priority lookup for initial/fallback TV focus.
 * Iterates selectors individually in priority order (never a single combined querySelectorAll,
 * which returns DOM order and incorrectly picked sticky navbar tabs before <main> cards).
 */
export function findInitialVisibleTarget(): HTMLElement | null {
  if (typeof document === 'undefined') return null;
  const mainRoot = document.querySelector<HTMLElement>('main') || document.body;
  const headerBottom = getStickyHeaderHeight();
  const clearance = headerBottom > 0 ? headerBottom + 8 : 0;

  const isDetailRoute = Boolean(
    mainRoot.querySelector('.btn-nav-back, .btn-play-large')
  );
  const selectors = isDetailRoute ? DETAIL_PRIORITY_SELECTORS : HOME_PRIORITY_SELECTORS;

  // Pass 1: First genuinely visible element intersecting the visible viewport below the sticky header
  for (const selector of selectors) {
    const matches = Array.from(mainRoot.querySelectorAll<HTMLElement>(selector));
    for (const el of matches) {
      if (el.closest?.('.main-header')) continue;
      if (isElementInViewport(el, clearance)) {
        return el;
      }
    }
  }

  // Pass 2: First visible element inside <main> (even if slightly outside current viewport)
  for (const selector of selectors) {
    const matches = Array.from(mainRoot.querySelectorAll<HTMLElement>(selector));
    for (const el of matches) {
      if (el.closest?.('.main-header')) continue;
      if (isElementVisible(el)) {
        return el;
      }
    }
  }

  // Pass 3: Sticky header fallback ONLY when at/near the top of the page (never when scrolled down)
  const scrollY = typeof window !== 'undefined' ? window.scrollY || 0 : 0;
  if (scrollY <= Math.max(headerBottom, 12)) {
    for (const selector of HEADER_FALLBACK_SELECTORS) {
      const matches = Array.from(document.querySelectorAll<HTMLElement>(selector));
      for (const el of matches) {
        if (isElementVisible(el)) {
          return el;
        }
      }
    }
  }

  return null;
}

/**
 * Activate the currently focused TV element (used by remote SELECT).
 * If nothing is focused yet, focuses the first visible interactive element first.
 */
export function activateFocusedTvElement(): boolean {
  if (typeof document === 'undefined') return false;
  const marked = document.querySelector<HTMLElement>(`.${TV_FOCUSED_CLASS}`);
  const active = document.activeElement as HTMLElement | null;
  const target =
    (marked && isElementVisible(marked) ? marked : null) ||
    (active && active !== document.body && active !== document.documentElement && isElementVisible(active)
      ? active
      : null);

  if (target) {
    target.click();
    return true;
  }

  const initial = findInitialVisibleTarget();
  if (initial) {
    applyTvFocus(initial);
    return true;
  }
  return false;
}

interface UseTVNavOptions {
  onBack?: () => void;
  isPlayerOpen?: boolean;
}

/**
 * Global Hook for Smart TV remote navigation (D-pad, Back / Escape, Input protection).
 */
export function useTVNav({ onBack, isPlayerOpen }: UseTVNavOptions = {}) {
  const lastActiveRef = useRef<HTMLElement | null>(null);

  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      // If player overlay is open, let PlayerModal handle all remote/keyboard navigation (Vanilla L6214 parity)
      if (
        isPlayerOpen ||
        document.body.classList.contains('watch-page') ||
        document.querySelector('#overlay.on, .prod-player-overlay')
      ) {
        return;
      }

      // 1. Back / Escape Navigation
      if (
        e.key === 'Escape' ||
        e.key === 'GoBack' ||
        e.key === 'Back' ||
        (e as any).keyCode === 10009 // Tizen Back
      ) {
        // If a dropdown or search is open, let its local handler close it
        const searchInput = document.querySelector<HTMLInputElement>('.search-input');
        const searchDropdown = document.querySelector('.search-dropdown');
        if (searchDropdown && document.activeElement === searchInput) {
          // Handled by search input's onKeyDown
          return;
        }

        // Otherwise navigate back
        e.preventDefault();
        if (onBack) {
          onBack();
        } else if (typeof window !== 'undefined') {
          window.history.back();
        }
        return;
      }

      // 2. Input Protection: Never intercept arrow keys while typing in text inputs or textareas
      const active = document.activeElement as HTMLElement | null;
      if (
        active &&
        (active.tagName === 'INPUT' ||
          active.tagName === 'TEXTAREA' ||
          (active.tagName === 'SELECT' && (e.key === 'ArrowUp' || e.key === 'ArrowDown')))
      ) {
        // Let the input perform its default behavior / cursor / dropdown navigation
        return;
      }

      // 3. Arrow Keys Navigation (D-pad)
      let direction: Direction | null = null;
      switch (e.key) {
        case 'ArrowUp':
        case 'Up':
          direction = 'up';
          break;
        case 'ArrowDown':
        case 'Down':
          direction = 'down';
          break;
        case 'ArrowLeft':
        case 'Left':
          direction = 'left';
          break;
        case 'ArrowRight':
        case 'Right':
          direction = 'right';
          break;
      }

      if (!direction) return;

      // Determine starting element for spatial calculation
      let currentEl = active;
      if (!currentEl || currentEl === document.body || currentEl === document.documentElement) {
        const marked = document.querySelector<HTMLElement>(`.${TV_FOCUSED_CLASS}`);
        if (marked && isElementVisible(marked)) {
          currentEl = marked;
        } else {
          const initialTarget = findInitialVisibleTarget();
          if (initialTarget) {
            e.preventDefault();
            applyTvFocus(initialTarget);
            lastActiveRef.current = initialTarget;
            return;
          }
          return;
        }
      }

      const nextTarget = getSpatialFocusTarget(currentEl, direction);
      if (nextTarget) {
        e.preventDefault();
        applyTvFocus(nextTarget);
        lastActiveRef.current = nextTarget;
      }
    };

    const handlePointerDown = () => {
      clearTvFocus();
    };

    window.addEventListener('keydown', handleKeyDown);
    window.addEventListener('pointerdown', handlePointerDown, { passive: true });
    return () => {
      window.removeEventListener('keydown', handleKeyDown);
      window.removeEventListener('pointerdown', handlePointerDown);
    };
  }, [onBack, isPlayerOpen]);

  return { lastActiveRef };
}

