// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, act, waitFor, fireEvent, cleanup } from '@testing-library/react';
import { PlayerModal } from '../PlayerModal';
import type { PlaybackTarget, SeriesSeasonResponse, StreamInfo } from '../../types';
import { saveContinueWatchingRecord, resolveContinueWatchingKey } from '../../../continue-watching/storage';

const mockRegisterPlayerCommandHandler = vi.fn();
const mockPublishTvPlaybackState = vi.fn();
const mockResolveStream = vi.fn();
const mockGetSeriesSeasons = vi.fn();

vi.mock('../../../../context/AuthContext', () => ({
  useAuth: () => ({
    username: 'tester',
    role: 'viewer',
    authenticated: true,
  }),
}));

vi.mock('../../../tv-remote', () => ({
  useTvRemote: () => ({
    registerPlayerCommandHandler: mockRegisterPlayerCommandHandler,
    publishTvPlaybackState: mockPublishTvPlaybackState,
  }),
}));

vi.mock('../../services/playerService', async () => {
  const actual = await vi.importActual<typeof import('../../services/playerService')>(
    '../../services/playerService'
  );
  return {
    ...actual,
    resolveStream: (...args: any[]) => mockResolveStream(...args),
    getSeriesSeasons: (...args: any[]) => mockGetSeriesSeasons(...args),
  };
});

vi.mock('../../hooks/useHlsPlayer', () => ({
  useHlsPlayer: () => ({ hlsInstance: null }),
}));

const SERIES_SEASONS: SeriesSeasonResponse = {
  is_series: true,
  title: 'Test Show',
  current_season: 1,
  current_episode: 1,
  seasons: [
    {
      season_number: 1,
      name: 'Season 1',
      episode_count: 3,
      episodes: [
        { s: 1, e: 1, episode_number: 1, name: 'Episode 1', movie_id: 101 },
        { s: 1, e: 2, episode_number: 2, name: 'Episode 2', movie_id: 102 },
        { s: 1, e: 3, episode_number: 3, name: 'Episode 3', movie_id: 103 },
      ],
    },
  ],
};

function makeHlsStream(url: string, extraServers: StreamInfo['servers'] = []): StreamInfo {
  return {
    kind: 'hls',
    type: 'hls',
    url,
    servers: [
      { label: 'Server 1 (HLS)', kind: 'hls', url },
      ...extraServers,
    ],
  };
}

const EP1_TARGET: PlaybackTarget = {
  id: 101,
  canonicalSeriesId: 'series_show',
  title: 'Test Show',
  year: '2026',
  poster: '/poster.jpg',
  isSeries: true,
  season: 1,
  episode: 1,
  source: 'yomovies',
};

function setVideoMetrics(
  video: HTMLVideoElement,
  { currentTime, duration, paused = false }: { currentTime: number; duration: number; paused?: boolean }
) {
  Object.defineProperty(video, 'currentTime', { configurable: true, writable: true, value: currentTime });
  Object.defineProperty(video, 'duration', { configurable: true, writable: true, value: duration });
  Object.defineProperty(video, 'paused', { configurable: true, writable: true, value: paused });
}

describe('Play Next Button Episode Transition Lifecycle', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    window.localStorage.clear();
    // Mock window.fetch for /api/movie/:id metadata calls
    vi.spyOn(window, 'fetch').mockResolvedValue({
      ok: true,
      json: async () => ({ id: 101, title: 'Test Show', year: '2026', source: 'yomovies' }),
    } as Response);
    mockGetSeriesSeasons.mockResolvedValue(SERIES_SEASONS);
    vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => {});
    vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => {});
    vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue(undefined);
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it('1-5. Full lifecycle: Ep 1 ends -> Play Next shows -> click hides it -> Ep 2 starts & stays hidden (even on stale Ep 1 ended) -> Ep 2 ends -> Play Next shows for Ep 3', async () => {
    mockResolveStream.mockImplementation(async (id: number) =>
      makeHlsStream(`https://cdn.example.com/ep-${id}.m3u8`)
    );

    const { container, queryByRole } = render(
      <PlayerModal isOpen={true} target={EP1_TARGET} onClose={vi.fn()} />
    );

    await waitFor(() => {
      expect(mockResolveStream).toHaveBeenCalledWith(101, expect.objectContaining({ season: 1, episode: 1 }));
      expect(container.querySelector('#v')).toBeTruthy();
    });

    const video = container.querySelector('#v') as HTMLVideoElement;

    // Episode 1 starts playing at 10s / 2400s -> Play Next MUST be hidden
    act(() => {
      setVideoMetrics(video, { currentTime: 10, duration: 2400, paused: false });
      video.dispatchEvent(new Event('play'));
      video.dispatchEvent(new Event('durationchange'));
      video.dispatchEvent(new Event('timeupdate'));
    });
    expect(queryByRole('button', { name: /Play Next/i })).toBeNull();

    // 1. Episode 1 reaches ending (remaining = 60s <= 180s) -> Play Next appears for S01 E02
    act(() => {
      setVideoMetrics(video, { currentTime: 2340, duration: 2400, paused: false });
      video.dispatchEvent(new Event('timeupdate'));
    });

    await waitFor(() => {
      expect(queryByRole('button', { name: /Play Next/i })).toBeTruthy();
    });
    expect(container.querySelector('#next-ep-popup')?.textContent).toContain('S01 E02');

    // 2. Click Play Next -> button MUST immediately disappear
    const playNextBtn = queryByRole('button', { name: /Play Next/i })!;
    act(() => {
      fireEvent.click(playNextBtn);
    });
    expect(queryByRole('button', { name: /Play Next/i })).toBeNull();

    // Wait for Episode 2 stream to resolve
    await waitFor(() => {
      expect(mockResolveStream).toHaveBeenCalledWith(102, expect.objectContaining({ season: 1, episode: 2 }));
    });

    // 3. Episode 2 begins playing at 2s / 2400s -> Play Next MUST remain hidden
    act(() => {
      setVideoMetrics(video, { currentTime: 2, duration: 2400, paused: false });
      video.dispatchEvent(new Event('play'));
      video.dispatchEvent(new Event('durationchange'));
      video.dispatchEvent(new Event('timeupdate'));
    });
    expect(queryByRole('button', { name: /Play Next/i })).toBeNull();

    // 4. Stale Episode 1 `ended` event fires right after Episode 2 starts (at currentTime=2s) -> button MUST remain hidden
    act(() => {
      video.dispatchEvent(new Event('ended'));
    });
    expect(queryByRole('button', { name: /Play Next/i })).toBeNull();

    // 5. Episode 2 legitimately reaches its ending (2300s / 2400s) -> Play Next appears again for S01 E03
    act(() => {
      setVideoMetrics(video, { currentTime: 2300, duration: 2400, paused: false });
      video.dispatchEvent(new Event('timeupdate'));
    });

    await waitFor(() => {
      expect(queryByRole('button', { name: /Play Next/i })).toBeTruthy();
    });
    expect(container.querySelector('#next-ep-popup')?.textContent).toContain('S01 E03');
  });

  it('6. Clicking Play Next repeatedly during an episode transition does not skip episodes', async () => {
    let resolveEp2!: (info: StreamInfo) => void;
    mockResolveStream
      .mockResolvedValueOnce(makeHlsStream('https://cdn.example.com/ep-101.m3u8'))
      .mockImplementationOnce(
        () =>
          new Promise<StreamInfo>((resolve) => {
            resolveEp2 = resolve;
          })
      );

    const { container, queryByRole } = render(
      <PlayerModal isOpen={true} target={EP1_TARGET} onClose={vi.fn()} />
    );

    await waitFor(() => {
      expect(mockResolveStream).toHaveBeenCalledTimes(1);
    });

    const video = container.querySelector('#v') as HTMLVideoElement;
    act(() => {
      setVideoMetrics(video, { currentTime: 2350, duration: 2400, paused: false });
      video.dispatchEvent(new Event('play'));
      video.dispatchEvent(new Event('durationchange'));
      video.dispatchEvent(new Event('timeupdate'));
    });

    await waitFor(() => {
      expect(queryByRole('button', { name: /Play Next/i })).toBeTruthy();
    });

    // Click Play Next once -> starts loading Ep 2
    act(() => {
      fireEvent.click(queryByRole('button', { name: /Play Next/i })!);
    });

    // Simulate rapid duplicate NEXT_EPISODE triggers via TV remote handler while Ep 2 is still resolving
    const handlerCalls = mockRegisterPlayerCommandHandler.mock.calls.filter(
      (c) => typeof c[0] === 'function'
    );
    const tvHandler = handlerCalls[handlerCalls.length - 1][0];
    act(() => {
      tvHandler({ command: 'NEXT_EPISODE' });
      tvHandler({ command: 'NEXT_EPISODE' });
    });

    // Only Ep 1 and Ep 2 should have been requested — Ep 3 must NOT be skipped to!
    expect(mockResolveStream).toHaveBeenCalledTimes(2);
    expect(mockResolveStream).toHaveBeenLastCalledWith(
      102,
      expect.objectContaining({ season: 1, episode: 2 })
    );

    // Finish Ep 2 load cleanly
    act(() => {
      resolveEp2(makeHlsStream('https://cdn.example.com/ep-102.m3u8'));
    });
    await waitFor(() => {
      expect(queryByRole('button', { name: /Play Next/i })).toBeNull();
    });
  });

  it('7. Final available episode reaches its ending -> Play Next remains hidden', async () => {
    mockResolveStream.mockResolvedValue(makeHlsStream('https://cdn.example.com/ep-103.m3u8'));

    const ep3Target: PlaybackTarget = {
      ...EP1_TARGET,
      id: 103,
      season: 1,
      episode: 3,
    };

    const { container, queryByRole } = render(
      <PlayerModal isOpen={true} target={ep3Target} onClose={vi.fn()} />
    );

    await waitFor(() => {
      expect(mockResolveStream).toHaveBeenCalledWith(103, expect.objectContaining({ season: 1, episode: 3 }));
    });

    const video = container.querySelector('#v') as HTMLVideoElement;
    act(() => {
      setVideoMetrics(video, { currentTime: 2380, duration: 2400, paused: false });
      video.dispatchEvent(new Event('play'));
      video.dispatchEvent(new Event('durationchange'));
      video.dispatchEvent(new Event('timeupdate'));
      video.dispatchEvent(new Event('ended'));
    });

    expect(queryByRole('button', { name: /Play Next/i })).toBeNull();
  });

  it('8. Manually selecting another episode resets the previous episode Play Next state', async () => {
    mockResolveStream.mockImplementation(async (id: number) =>
      makeHlsStream(`https://cdn.example.com/ep-${id}.m3u8`)
    );

    const { container, queryByRole, getByText } = render(
      <PlayerModal isOpen={true} target={EP1_TARGET} onClose={vi.fn()} />
    );

    await waitFor(() => {
      expect(mockResolveStream).toHaveBeenCalledTimes(1);
      expect(getByText('Ep 2')).toBeTruthy();
    });

    const video = container.querySelector('#v') as HTMLVideoElement;
    act(() => {
      setVideoMetrics(video, { currentTime: 2350, duration: 2400, paused: false });
      video.dispatchEvent(new Event('play'));
      video.dispatchEvent(new Event('durationchange'));
      video.dispatchEvent(new Event('timeupdate'));
    });

    await waitFor(() => {
      expect(queryByRole('button', { name: /Play Next/i })).toBeTruthy();
    });

    // Manually click Episode 2 chip -> Play Next immediately hides and stays hidden
    act(() => {
      fireEvent.click(getByText('Ep 2'));
    });
    expect(queryByRole('button', { name: /Play Next/i })).toBeNull();

    await waitFor(() => {
      expect(mockResolveStream).toHaveBeenCalledWith(102, expect.objectContaining({ season: 1, episode: 2 }));
    });
    expect(queryByRole('button', { name: /Play Next/i })).toBeNull();
  });

  it('9. Failed episode loading does not display Play Next', async () => {
    mockResolveStream
      .mockResolvedValueOnce(makeHlsStream('https://cdn.example.com/ep-101.m3u8'))
      .mockRejectedValueOnce(new Error('Upstream stream failed'));

    const { container, queryByRole } = render(
      <PlayerModal isOpen={true} target={EP1_TARGET} onClose={vi.fn()} />
    );

    await waitFor(() => {
      expect(mockResolveStream).toHaveBeenCalledTimes(1);
    });

    const video = container.querySelector('#v') as HTMLVideoElement;
    act(() => {
      setVideoMetrics(video, { currentTime: 2350, duration: 2400, paused: false });
      video.dispatchEvent(new Event('play'));
      video.dispatchEvent(new Event('durationchange'));
      video.dispatchEvent(new Event('timeupdate'));
    });

    await waitFor(() => {
      expect(queryByRole('button', { name: /Play Next/i })).toBeTruthy();
    });

    // Transition to Ep 2 which fails to resolve
    act(() => {
      fireEvent.click(queryByRole('button', { name: /Play Next/i })!);
    });

    await waitFor(() => {
      expect(mockResolveStream).toHaveBeenCalledTimes(2);
    });

    // Even if a stray ended event fires after failed load, Play Next must stay hidden
    act(() => {
      video.dispatchEvent(new Event('ended'));
    });
    expect(queryByRole('button', { name: /Play Next/i })).toBeNull();
  });

  it('10. Existing playback resume and server switching remain intact', async () => {
    const scopedKey = resolveContinueWatchingKey('tester', 'viewer', true);
    saveContinueWatchingRecord(scopedKey, {
      contentId: 'series_series_show_s1_e1',
      id: 101,
      series_id: 'series_show',
      title: 'Test Show',
      poster: '/poster.jpg',
      year: '2026',
      is_series: true,
      season: 1,
      episode: 1,
      source: 'yomovies',
      is_hindi_dubbed: false,
      currentTime: 420,
      duration: 2400,
      hasVerifiedDuration: true,
      progressPct: 18,
      isCompleted: false,
      updatedAt: Date.now(),
    });

    mockResolveStream.mockResolvedValue({
      type: 'iframe',
      url: 'https://embed.vidsrc.si/embed/tv/101/1/1',
      servers: [
        { label: 'Server 1 (VIP - No ADS)', kind: 'iframe', url: 'https://embed.vidsrc.si/embed/tv/101/1/1' },
        { label: 'Server 2 (Backup)', kind: 'hls', url: 'https://cdn.example.com/ep-101-s2.m3u8' },
      ],
    });

    const { getByText, getByRole, queryByRole } = render(
      <PlayerModal isOpen={true} target={EP1_TARGET} onClose={vi.fn()} />
    );

    await waitFor(() => {
      expect(getByText('Server 2 (Backup)')).toBeTruthy();
    });

    // Resume prompt should still be offered for saved 420s position
    expect(getByRole('button', { name: /Resume from 7:00/i })).toBeTruthy();

    // Switching servers works cleanly and does not erroneously trigger Play Next
    act(() => {
      fireEvent.click(getByText('Server 2 (Backup)'));
    });
    expect(getByText('Server 2 (Backup)').className).toContain('active');
    expect(queryByRole('button', { name: /Play Next/i })).toBeNull();
  });
});
