import { describe, it, expect } from 'vitest';
import {
  identifyServerSource,
  providerSupportsTelemetry,
} from '../../services/playerService';

describe('identifyServerSource', () => {
  it('identifies SpeedoStream HLS as Direct HLS', () => {
    const res = identifyServerSource({
      label: 'Server 1 (Speedostream HLS) (Recommended)',
      url: '/proxy/hls?u=https%3A%2F%2Fspeedostream.com%2Fmaster.m3u8',
      kind: 'hls',
    });
    expect(res.mode).toBe('direct');
    expect(res.badgeLabel).toBe('DIRECT HLS');
    expect(res.displayName).toBe('SpeedoStream Direct');
  });

  it('identifies YMovies returning HLS accurately', () => {
    const res = identifyServerSource(
      {
        label: 'Server 1 (Speedostream HLS) (Recommended)',
        url: '/proxy/hls?u=https%3A%2F%2Fcdn.example%2Fv.m3u8',
        kind: 'hls',
      },
      'yomovies'
    );
    expect(res.mode).toBe('direct');
    expect(res.badgeLabel).toBe('DIRECT HLS');
    expect(res.displayName).toBe('YMovies / SpeedoStream Direct');
  });

  it('identifies YMovies iframe fallback as Embed', () => {
    const res = identifyServerSource(
      {
        label: 'Server 1 (Waaw)',
        url: 'https://waaw.to/f/abc',
        kind: 'iframe',
      },
      'yomovies'
    );
    expect(res.mode).toBe('embed');
    expect(res.badgeLabel).toBe('EMBED');
    expect(res.displayName).toContain('YMovies Embed');
  });

  it('identifies MoviesDrive PlayDrive as Embed, never Direct', () => {
    const srv = {
      label: 'Server 1 (PlayDrive - Native HD) (Recommended)',
      url: 'https://playdrive.vip/e/xyz123',
      kind: 'iframe' as const,
    };
    const res = identifyServerSource(srv, 'moviesdrive');
    expect(res.mode).toBe('embed');
    expect(res.badgeLabel).toBe('EMBED');
    expect(res.displayName).toBe('MoviesDrive (PlayDrive Embed)');
    expect(providerSupportsTelemetry(srv)).toBe(false);
  });

  it('preserves VIP – No ADS and FilmU labels as Embed', () => {
    const vip = identifyServerSource({
      label: 'Server 2 (VIP - No ADS)',
      url: 'https://embed.vidsrc.si/movie/123',
      kind: 'iframe',
    });
    expect(vip.mode).toBe('embed');
    expect(vip.badgeLabel).toBe('EMBED');
    expect(vip.displayName).toBe('VIP – No ADS');

    const filmu = identifyServerSource({
      label: 'Server 1 (FilmU - Fast HD) (Recommended)',
      url: 'https://embed.filmu.in/movie/123',
      kind: 'iframe',
    });
    expect(filmu.mode).toBe('embed');
    expect(filmu.badgeLabel).toBe('EMBED');
    expect(filmu.displayName).toBe('FilmU - Fast HD');
    expect(providerSupportsTelemetry({ label: 'FilmU', url: 'https://embed.filmu.in/movie/123', kind: 'iframe' })).toBe(false);
  });

  it('classifies MP4 and DASH direct streams accurately', () => {
    expect(
      identifyServerSource({ label: 'Direct MP4', url: 'https://cdn.example/video.mp4', kind: 'mp4' })
    ).toMatchObject({ mode: 'direct', badgeLabel: 'DIRECT MP4' });
    expect(
      identifyServerSource({ label: 'Direct DASH', url: 'https://cdn.example/manifest.mpd', kind: 'dash' })
    ).toMatchObject({ mode: 'direct', badgeLabel: 'DIRECT DASH' });
  });
});
