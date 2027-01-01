// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, act, waitFor } from '@testing-library/react';
import { PlayerModal } from '../PlayerModal';
import type { PlaybackTarget } from '../../types';

const mockRegisterPlayerCommandHandler = vi.fn();
const mockPublishTvPlaybackState = vi.fn();
const mockResolveStream = vi.fn();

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
    getSubtitleUrl: (id: number) => `/api/subtitles/${id}`,
    isPermittedIframeOrigin: () => true,
    cleanTitle: (t: string) => t,
    buildContentId: (t: { id: number }) => `movie_${t.id}`,
    getSeriesSeasons: vi.fn().mockResolvedValue(null),
    getNextEpisodeInfo: vi.fn().mockResolvedValue(null),
  };
});

vi.mock('../../hooks/useHlsPlayer', () => ({
  useHlsPlayer: () => ({ hlsInstance: null }),
}));

const SAMPLE_TARGET: PlaybackTarget = {
  id: 4242,
  title: 'Test Cinema Movie',
  year: '2026',
  poster: '/poster.jpg',
  isSeries: false,
  source: 'yomovies',
};

describe('PlayerModal TV Home & Background Teardown', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    Object.defineProperty(document, 'hidden', { configurable: true, value: false });
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('pauses and unloads <video> when closed externally (e.g., HOME navigation)', async () => {
    mockResolveStream.mockResolvedValue({
      type: 'hls',
      url: 'https://stream.example.com/master.m3u8',
      servers: [{ label: 'Server 1', kind: 'hls', url: 'https://stream.example.com/master.m3u8' }],
    });

    const onClose = vi.fn();
    const { container, rerender } = render(
      <PlayerModal isOpen={true} target={SAMPLE_TARGET} onClose={onClose} />
    );

    await waitFor(() => {
      expect(container.querySelector('video')).toBeTruthy();
    });

    const video = container.querySelector('video') as HTMLVideoElement;
    video.setAttribute('src', 'https://stream.example.com/master.m3u8');
    const pauseSpy = vi.spyOn(video, 'pause').mockImplementation(() => {});
    const loadSpy = vi.spyOn(video, 'load').mockImplementation(() => {});
    const removeAttrSpy = vi.spyOn(video, 'removeAttribute');

    // Simulate App setting playerTarget = null on HOME click / remote HOME
    rerender(<PlayerModal isOpen={false} target={null} onClose={onClose} />);

    expect(pauseSpy).toHaveBeenCalled();
    expect(removeAttrSpy).toHaveBeenCalledWith('src');
    expect(loadSpy).toHaveBeenCalled();
  });

  it('invokes full close teardown when receiving TV remote HOME command', async () => {
    mockResolveStream.mockResolvedValue({
      type: 'hls',
      url: 'https://stream.example.com/master.m3u8',
      servers: [{ label: 'Server 1', kind: 'hls', url: 'https://stream.example.com/master.m3u8' }],
    });

    const onClose = vi.fn();
    const { container } = render(
      <PlayerModal isOpen={true} target={SAMPLE_TARGET} onClose={onClose} />
    );

    await waitFor(() => {
      expect(container.querySelector('video')).toBeTruthy();
    });

    const video = container.querySelector('video') as HTMLVideoElement;
    const pauseSpy = vi.spyOn(video, 'pause').mockImplementation(() => {});
    const loadSpy = vi.spyOn(video, 'load').mockImplementation(() => {});

    // Grab the latest registered TV remote command handler
    const handlerCalls = mockRegisterPlayerCommandHandler.mock.calls.filter((c) => typeof c[0] === 'function');
    const handler = handlerCalls[handlerCalls.length - 1][0];

    act(() => {
      handler({ command: 'HOME' });
    });

    expect(pauseSpy).toHaveBeenCalled();
    expect(loadSpy).toHaveBeenCalled();
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('pauses native <video> on visibilitychange -> hidden and tears down on pagehide (TV physical Home button)', async () => {
    mockResolveStream.mockResolvedValue({
      type: 'hls',
      url: 'https://stream.example.com/master.m3u8',
      servers: [{ label: 'Server 1', kind: 'hls', url: 'https://stream.example.com/master.m3u8' }],
    });

    const { container } = render(
      <PlayerModal isOpen={true} target={SAMPLE_TARGET} onClose={vi.fn()} />
    );

    await waitFor(() => {
      expect(container.querySelector('video')).toBeTruthy();
    });

    const video = container.querySelector('video') as HTMLVideoElement;
    Object.defineProperty(video, 'paused', { configurable: true, value: false });
    const pauseSpy = vi.spyOn(video, 'pause').mockImplementation(() => {});
    const loadSpy = vi.spyOn(video, 'load').mockImplementation(() => {});
    const removeAttrSpy = vi.spyOn(video, 'removeAttribute');

    // Simulate TV pressing physical Home button -> tab becomes hidden
    act(() => {
      Object.defineProperty(document, 'hidden', { configurable: true, value: true });
      Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'hidden' });
      document.dispatchEvent(new Event('visibilitychange'));
    });

    expect(pauseSpy).toHaveBeenCalledTimes(1);

    // Simulate leaving the website completely -> pagehide
    act(() => {
      window.dispatchEvent(new Event('pagehide'));
    });

    expect(removeAttrSpy).toHaveBeenCalledWith('src');
    expect(loadSpy).toHaveBeenCalled();
  });

  it('blanks cross-origin <iframe> on visibilitychange -> hidden and restores on visible', async () => {
    mockResolveStream.mockResolvedValue({
      type: 'iframe',
      url: 'https://embed.example.com/e/abc123',
      servers: [{ label: 'Server 1', kind: 'iframe', url: 'https://embed.example.com/e/abc123' }],
    });

    const { container } = render(
      <PlayerModal isOpen={true} target={SAMPLE_TARGET} onClose={vi.fn()} />
    );

    await waitFor(() => {
      const iframe = container.querySelector('iframe') as HTMLIFrameElement | null;
      expect(iframe?.src).toContain('https://embed.example.com/e/abc123');
    });

    const iframe = container.querySelector('iframe') as HTMLIFrameElement;

    // Hide page (TV Home button) -> iframe must be blanked so audio cannot keep playing
    act(() => {
      Object.defineProperty(document, 'hidden', { configurable: true, value: true });
      Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'hidden' });
      document.dispatchEvent(new Event('visibilitychange'));
    });

    expect(iframe.src).toBe('about:blank');

    // Return to page -> iframe URL restored
    act(() => {
      Object.defineProperty(document, 'hidden', { configurable: true, value: false });
      Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
      document.dispatchEvent(new Event('visibilitychange'));
    });

    expect(iframe.src).toContain('https://embed.example.com/e/abc123');
  });

  it('TV Back step-by-step: 1st Back pauses playing movie (stays on player), 2nd Back closes to previous page', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    mockResolveStream.mockResolvedValue({
      type: 'hls',
      url: 'https://stream.example.com/master.m3u8',
      servers: [{ label: 'Server 1', kind: 'hls', url: 'https://stream.example.com/master.m3u8' }],
    });

    const onClose = vi.fn();
    const { container } = render(
      <PlayerModal isOpen={true} target={SAMPLE_TARGET} onClose={onClose} />
    );

    await waitFor(() => {
      expect(container.querySelector('video')).toBeTruthy();
    });

    const video = container.querySelector('video') as HTMLVideoElement;
    let isPaused = false;
    Object.defineProperty(video, 'paused', {
      configurable: true,
      get: () => isPaused,
    });
    const pauseSpy = vi.spyOn(video, 'pause').mockImplementation(() => {
      isPaused = true;
    });
    const loadSpy = vi.spyOn(video, 'load').mockImplementation(() => {});
    const historyBackSpy = vi.spyOn(window.history, 'back').mockImplementation(() => {});

    // 1st Back press on TV remote while playing -> MUST pause and NOT close player
    act(() => {
      window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Back', bubbles: true }));
    });

    expect(pauseSpy).toHaveBeenCalledTimes(1);
    expect(onClose).not.toHaveBeenCalled();

    // Advance past 320ms duplicate-event debounce window
    vi.advanceTimersByTime(400);

    // 2nd Back press while paused -> MUST close player back to Movie Detail / Discovery page WITHOUT calling window.history.back()
    act(() => {
      window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Back', bubbles: true }));
    });

    expect(onClose).toHaveBeenCalledTimes(1);
    expect(loadSpy).toHaveBeenCalled();
    expect(historyBackSpy).not.toHaveBeenCalled();
    vi.useRealTimers();
  });

  it('TV browser popstate Back on iframe: 1st popstate pauses & re-pushes guard, 2nd popstate closes player', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    mockResolveStream.mockResolvedValue({
      type: 'iframe',
      url: 'https://embed.example.com/e/tv123',
      servers: [{ label: 'Server 1', kind: 'iframe', url: 'https://embed.example.com/e/tv123' }],
    });

    const pushStateSpy = vi.spyOn(window.history, 'pushState');
    const onClose = vi.fn();
    const { container } = render(
      <PlayerModal isOpen={true} target={SAMPLE_TARGET} onClose={onClose} />
    );

    await waitFor(() => {
      const iframe = container.querySelector('iframe') as HTMLIFrameElement | null;
      expect(iframe?.src).toContain('https://embed.example.com/e/tv123');
    });

    // Sentinel history entry pushed on open
    expect(pushStateSpy).toHaveBeenCalled();
    const pushesAfterOpen = pushStateSpy.mock.calls.length;

    // 1st physical TV Back triggering browser popstate -> pauses & re-pushes guard, does NOT close
    act(() => {
      window.dispatchEvent(new PopStateEvent('popstate'));
    });

    expect(onClose).not.toHaveBeenCalled();
    expect(pushStateSpy.mock.calls.length).toBeGreaterThan(pushesAfterOpen);

    // Advance past debounce window
    vi.advanceTimersByTime(400);

    // 2nd physical TV Back triggering browser popstate -> closes player back to Movie Detail page
    act(() => {
      window.dispatchEvent(new PopStateEvent('popstate'));
    });

    expect(onClose).toHaveBeenCalledTimes(1);
    vi.useRealTimers();
  });
});
