// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, waitFor, cleanup } from '@testing-library/react';
import { PlayerModal } from '../PlayerModal';
import { PlaybackTarget, StreamInfo } from '../../types';

const mockResolveStream = vi.fn();
const mockGetSeriesSeasons = vi.fn();

vi.mock('../../services/playerService', async () => {
  const actual = await vi.importActual<typeof import('../../services/playerService')>('../../services/playerService');
  return {
    ...actual,
    resolveStream: (...args: any[]) => mockResolveStream(...args),
    getSeriesSeasons: (...args: any[]) => mockGetSeriesSeasons(...args),
  };
});

vi.mock('../../../../context/AuthContext', () => ({
  useAuth: () => ({
    username: 'tester',
    role: 'viewer',
    authenticated: true,
  }),
}));

vi.mock('../../hooks/useHlsPlayer', () => ({
  useHlsPlayer: () => ({ hlsInstance: null }),
}));

vi.mock('../../hooks/usePlaybackProgress', () => ({
  usePlaybackProgress: () => ({
    currentTime: 0,
    duration: 0,
    isPlaying: false,
    isEnded: false,
    flushProgress: vi.fn(),
  }),
}));

vi.mock('../../../continue-watching', () => ({
  clearPlaybackProgress: vi.fn(),
}));

vi.mock('../../../tv-remote', () => ({
  useTvRemote: () => ({
    registerPlayerCommandHandler: vi.fn(),
    publishTvPlaybackState: vi.fn(),
  }),
}));

const NATIVE_EP1: StreamInfo = {
  kind: 'hls',
  url: '/proxy/hls?u=https%3A%2F%2Fcdn.example%2Fym-ep1.m3u8',
  servers: [
    { label: 'YM (Hindi / Original)', url: '/proxy/hls?u=https%3A%2F%2Fcdn.example%2Fym-ep1.m3u8', kind: 'hls', is_external_fallback: false },
    { label: 'YM Backup', url: '/proxy/hls?u=https%3A%2F%2Fcdn.example%2Fym-ep1-b.m3u8', kind: 'hls', is_external_fallback: false },
  ],
  source_available: true,
  external_fallback: false,
  movie_id: 525,
  season: 1,
  episode: 1,
};

const EXTERNAL_EP2: StreamInfo = {
  kind: 'iframe',
  url: 'https://embed.vidsrc.si/embed/tv/284753/1/2',
  servers: [
    { label: 'External Fallback (VidSrc)', url: 'https://embed.vidsrc.si/embed/tv/284753/1/2', kind: 'iframe', is_external_fallback: true },
    { label: 'External Fallback (VidFast)', url: 'https://vidfast.pro/tv/284753/1/2', kind: 'iframe', is_external_fallback: true },
  ],
  source_available: false,
  external_fallback: true,
  movie_id: 525,
  season: 1,
  episode: 2,
};

const UNAVAILABLE_EP3: StreamInfo = {
  kind: 'hls',
  url: '',
  servers: [],
  source_available: false,
  external_fallback: false,
  movie_id: 525,
  season: 1,
  episode: 3,
};

const BASE_TARGET: PlaybackTarget = {
  id: 525,
  title: 'Operation Safed Sagar',
  year: '2026',
  isSeries: true,
  season: 1,
  episode: 1,
  source: 'yomovies',
};

describe('ExternalFallbackSelection', () => {
  beforeEach(() => {
    mockGetSeriesSeasons.mockResolvedValue({
      is_series: true,
      title: 'Operation Safed Sagar',
      seasons: [{ season_number: 1, episodes: [1, 2, 3] }],
    });
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it('auto-selects native server when source_available is true', async () => {
    mockResolveStream.mockResolvedValue(NATIVE_EP1);
    render(<PlayerModal isOpen target={BASE_TARGET} onClose={vi.fn()} />);

    const nativeBtn = await screen.findByRole('button', { name: /YM \(Hindi \/ Original\)/i });
    expect(nativeBtn.className).toContain('active');
  });

  it('does NOT auto-select or auto-load external fallback, and requires explicit click', async () => {
    mockResolveStream.mockResolvedValue(EXTERNAL_EP2);
    const { container } = render(
      <PlayerModal isOpen target={{ ...BASE_TARGET, episode: 2 }} onClose={vi.fn()} />
    );

    const extBtn = await screen.findByRole('button', { name: /External Fallback \(VidSrc\)/i });
    expect(extBtn.className).not.toContain('active');
    expect(screen.getByText(/Selected source does not have this episode/i)).toBeDefined();
    expect(container.querySelector('#p-iframe')?.getAttribute('src')).toBe('about:blank');

    fireEvent.click(extBtn);
    await waitFor(() => {
      expect(extBtn.className).toContain('active');
      expect(container.querySelector('#p-iframe')?.getAttribute('src')).toBe('https://embed.vidsrc.si/embed/tv/284753/1/2');
    });
  });

  it('clears previous external selection on episode switch and shows unavailable for empty servers', async () => {
    mockResolveStream.mockImplementation(async (_id, opts) => {
      if (opts?.episode === 2) return EXTERNAL_EP2;
      if (opts?.episode === 3) return UNAVAILABLE_EP3;
      return NATIVE_EP1;
    });

    const { container, rerender } = render(
      <PlayerModal isOpen target={{ ...BASE_TARGET, episode: 2 }} onClose={vi.fn()} />
    );

    const extBtn = await screen.findByRole('button', { name: /External Fallback \(VidSrc\)/i });
    fireEvent.click(extBtn);
    await waitFor(() => {
      expect(container.querySelector('#p-iframe')?.getAttribute('src')).toBe('https://embed.vidsrc.si/embed/tv/284753/1/2');
    });

    rerender(<PlayerModal isOpen target={{ ...BASE_TARGET, episode: 3 }} onClose={vi.fn()} />);
    await screen.findByText(/No playable stream available for this title across verified sources/i);
    expect(container.querySelector('#p-iframe')?.getAttribute('src')).toBe('about:blank');
  });
});
