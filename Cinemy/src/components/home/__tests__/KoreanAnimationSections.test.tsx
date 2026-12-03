// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, waitFor, fireEvent, cleanup, within } from '@testing-library/react';
import { HomePage } from '../HomePage';
import type { MovieItem } from '../../../types/catalogue';

const mockNavigate = vi.fn();
vi.mock('../../../router', () => ({
  useRouter: () => ({ navigate: mockNavigate }),
}));

vi.mock('../../../context/AuthContext', () => ({
  useAuth: () => ({
    authenticated: true,
    username: 'viewer',
    role: 'viewer',
    loading: false,
    error: null,
    isStorageOutage: false,
    refreshAuth: vi.fn(),
    logout: vi.fn(),
  }),
}));

vi.mock('../../../features/watchlist', () => ({
  useWatchlist: () => ({
    items: [],
    itemCount: 0,
    isInList: () => false,
    addItem: vi.fn(),
    removeItem: vi.fn(),
    refresh: vi.fn(),
  }),
}));

vi.mock('../../../features/continue-watching', () => ({
  ContinueWatchingSection: () => <div data-testid="cw-section">Continue Watching</div>,
}));

vi.mock('../../../features/player', () => ({
  PlayerModal: () => null,
}));

vi.mock('../../../hooks/useLazySection', () => ({
  useLazySection: () => ({ ref: { current: null }, isTriggered: true }),
}));

const makeItem = (id: number, title: string, is_series = 0): MovieItem => ({
  id,
  title,
  year: '2025',
  poster: 'https://example.com/poster.jpg',
  rating: 8.4,
  imdb: '8.4',
  quality: '1080p',
  genres: ['Drama'],
  is_series,
  source: 'yomovies',
  is_hindi_dubbed: false,
});

const mockGetHero = vi.fn();
const mockGetRecentlyAdded = vi.fn();
const mockGetRecentlyUpgraded = vi.fn();
const mockGetTrending = vi.fn();
const mockGetRecommended = vi.fn();
const mockGetEvergreen = vi.fn();
const mockGetKoreanDiscovery = vi.fn();
const mockGetAnimationDiscovery = vi.fn();
const mockGetCatalogYears = vi.fn();
const mockGetMovies = vi.fn();
const mockGetHomepagePreferences = vi.fn();

vi.mock('../../../api/catalogue', () => ({
  getHero: (...args: any[]) => mockGetHero(...args),
  getRecentlyAdded: (...args: any[]) => mockGetRecentlyAdded(...args),
  getRecentlyUpgraded: (...args: any[]) => mockGetRecentlyUpgraded(...args),
  getTrending: (...args: any[]) => mockGetTrending(...args),
  getRecommended: (...args: any[]) => mockGetRecommended(...args),
  getEvergreen: (...args: any[]) => mockGetEvergreen(...args),
  getKoreanDiscovery: (...args: any[]) => mockGetKoreanDiscovery(...args),
  getAnimationDiscovery: (...args: any[]) => mockGetAnimationDiscovery(...args),
  getCatalogYears: (...args: any[]) => mockGetCatalogYears(...args),
  getMovies: (...args: any[]) => mockGetMovies(...args),
  getHomepagePreferences: (...args: any[]) => mockGetHomepagePreferences(...args),
  resolvePosterFallback: vi.fn().mockResolvedValue(null),
  resolveBackdrop: vi.fn().mockResolvedValue(null),
}));

beforeEach(() => {
  vi.clearAllMocks();
  mockGetHomepagePreferences.mockResolvedValue({
    recently_added_enabled: true,
    recently_upgraded_enabled: false,
    recently_added_window_months: 3,
    recently_upgraded_window_months: 3,
    default_sort: 'first_added',
    allowed_qualities: [],
  });
  mockGetHero.mockResolvedValue({ total: 1, items: [makeItem(1, 'Hero Pick')], mode: 'editorial_hero' });
  mockGetRecentlyAdded.mockResolvedValue({ total: 1, items: [makeItem(2, 'Recent Pick')], window_months: 3 });
  mockGetRecentlyUpgraded.mockResolvedValue({ total: 0, items: [], window_months: 3 });
  mockGetTrending.mockResolvedValue({ total: 1, items: [makeItem(3, 'Trending Pick')], mode: 'fallback_trending', is_fallback: true });
  mockGetRecommended.mockResolvedValue({ total: 1, items: [makeItem(4, 'Evergreen Pick')], personalized: false, mode: 'evergreen_fallback' });
  mockGetEvergreen.mockResolvedValue({ total: 1, items: [makeItem(4, 'Evergreen Pick')], mode: 'evergreen_picks' });
  mockGetCatalogYears.mockResolvedValue({ years: [{ year: '2025', count: 10 }], older_count: 5 });
  mockGetMovies.mockResolvedValue({ total: 1, page: 1, per_page: 36, items: [makeItem(5, 'Catalog Movie')], has_more: false });

  mockGetKoreanDiscovery.mockResolvedValue({
    total: 35,
    page: 1,
    per_page: 30,
    has_more: true,
    items: [makeItem(101, 'Squid Game', 1), makeItem(102, 'Parasite', 0)],
    mode: 'korean_discovery',
    category: 'korean',
  });
  mockGetAnimationDiscovery.mockResolvedValue({
    total: 40,
    page: 1,
    per_page: 30,
    has_more: true,
    items: [makeItem(201, 'Your Name', 0), makeItem(202, 'Attack on Titan', 1)],
    mode: 'animation_discovery',
    category: 'animation',
  });
});

afterEach(() => {
  cleanup();
});

describe('Korean and Animation Homepage Discovery Sections & See All Grids', () => {
  it('renders both Korean and Animation sections without duplicate API calls', async () => {
    render(
      <HomePage
        activeCategory={{ category: 'all' }}
        onSelectCategory={vi.fn()}
        onResetCategory={vi.fn()}
      />
    );

    await waitFor(() => {
      expect(screen.getByText('Squid Game')).toBeTruthy();
      expect(screen.getByText('Your Name')).toBeTruthy();
    });

    // Both sections exist alongside existing homepage sections
    expect(document.querySelector('#section-korean')).toBeTruthy();
    expect(document.querySelector('#section-animation')).toBeTruthy();
    expect(document.querySelector('#section-recently-added')).toBeTruthy();
    expect(document.querySelector('#section-trending-now')).toBeTruthy();

    // No duplicate API calls on initial render
    expect(mockGetKoreanDiscovery).toHaveBeenCalledTimes(1);
    expect(mockGetKoreanDiscovery).toHaveBeenCalledWith({ limit: 30, page: 1 });
    expect(mockGetAnimationDiscovery).toHaveBeenCalledTimes(1);
    expect(mockGetAnimationDiscovery).toHaveBeenCalledWith({ limit: 30, page: 1 });
  });

  it('opens Korean See All 5-column grid and loads page 2 via Load More', async () => {
    mockGetKoreanDiscovery
      .mockResolvedValueOnce({
        total: 35,
        page: 1,
        per_page: 30,
        has_more: true,
        items: [makeItem(101, 'Squid Game', 1)],
        mode: 'korean_discovery',
        category: 'korean',
      })
      .mockResolvedValueOnce({
        total: 35,
        page: 1,
        per_page: 30,
        has_more: true,
        items: [makeItem(101, 'Squid Game', 1)],
        mode: 'korean_discovery',
        category: 'korean',
      })
      .mockResolvedValueOnce({
        total: 35,
        page: 2,
        per_page: 30,
        has_more: false,
        items: [makeItem(103, 'Train to Busan', 0)],
        mode: 'korean_discovery',
        category: 'korean',
      });

    render(
      <HomePage
        activeCategory={{ category: 'all' }}
        onSelectCategory={vi.fn()}
        onResetCategory={vi.fn()}
      />
    );

    await waitFor(() => expect(screen.getByText('Squid Game')).toBeTruthy());

    const koreanSection = document.querySelector('#section-korean') as HTMLElement;
    const seeAllBtn = within(koreanSection).getByRole('button', { name: /see all/i });
    expect(seeAllBtn).toBeTruthy();
    fireEvent.click(seeAllBtn);

    await waitFor(() => {
      const grid = document.querySelector('.content-grid--five-col');
      expect(grid).toBeTruthy();
      expect(grid?.getAttribute('data-columns')).toBe('5');
    });

    const loadMoreBtn = await screen.findByRole('button', { name: /load more/i });
    fireEvent.click(loadMoreBtn);

    await waitFor(() => {
      expect(screen.getByText('Train to Busan')).toBeTruthy();
    });
  });

  it('opens Animation See All grid and supports Anime subcategory filtering', async () => {
    render(
      <HomePage
        activeCategory={{ category: 'all' }}
        onSelectCategory={vi.fn()}
        onResetCategory={vi.fn()}
      />
    );

    await waitFor(() => expect(screen.getByText('Your Name')).toBeTruthy());

    const animSection = document.querySelector('#section-animation') as HTMLElement;
    const seeAllBtn = within(animSection).getByRole('button', { name: /see all/i });
    fireEvent.click(seeAllBtn);

    const regionSelect = await screen.findByLabelText('Filter by animation region');
    fireEvent.change(regionSelect, { target: { value: 'anime' } });

    await waitFor(() => {
      expect(mockGetAnimationDiscovery).toHaveBeenCalledWith(
        expect.objectContaining({ limit: 30, page: 1, subcategory: 'anime' })
      );
    });
  });
});
