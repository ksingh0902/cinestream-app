import React, { useRef, useState, useEffect, useCallback } from 'react';
import { ChevronLeft, ChevronRight, ArrowRight } from 'lucide-react';
import { MovieItem } from '../../types/catalogue';
import { ContentCard } from './ContentCard';
import { LoadingSkeleton } from '../common/LoadingSkeleton';

interface DiscoveryRowProps {
  id: string;
  title: string;
  icon?: React.ReactNode;
  count?: number;
  items: MovieItem[];
  loading?: boolean;
  error?: string | null;
  onRetry?: () => void;
  emptyMessage?: string;
  onSelectMovie: (id: number, title: string) => void;
  onSeeAll?: () => void;
  seeAllLabel?: string;
  isUpgradeRow?: boolean;
  hasMoreHorizontal?: boolean;
  loadingMoreHorizontal?: boolean;
  onLoadMoreHorizontal?: () => void;
}

export const DiscoveryRow: React.FC<DiscoveryRowProps> = ({
  id,
  title,
  icon,
  items,
  loading = false,
  error = null,
  onRetry,
  emptyMessage = 'No titles found in this section.',
  onSelectMovie,
  onSeeAll,
  seeAllLabel = 'See All',
  isUpgradeRow = false,
  hasMoreHorizontal = false,
  loadingMoreHorizontal = false,
  onLoadMoreHorizontal,
}) => {
  const scrollContainerRef = useRef<HTMLDivElement | null>(null);
  const [canScrollLeft, setCanScrollLeft] = useState(false);
  const [canScrollRight, setCanScrollRight] = useState(false);

  const updateScrollBounds = useCallback(() => {
    const container = scrollContainerRef.current;
    if (!container) {
      setCanScrollLeft(false);
      setCanScrollRight(false);
      return;
    }
    const maxScrollLeft = Math.max(0, container.scrollWidth - container.clientWidth);
    const hasHorizontalOverflow = maxScrollLeft > 2;
    setCanScrollLeft(hasHorizontalOverflow && container.scrollLeft > 2);
    setCanScrollRight(
      (hasHorizontalOverflow && container.scrollLeft < maxScrollLeft - 2) ||
      Boolean(hasMoreHorizontal)
    );
  }, [hasMoreHorizontal]);

  useEffect(() => {
    if (loading || error || items.length === 0) {
      setCanScrollLeft(false);
      setCanScrollRight(false);
      return;
    }
    updateScrollBounds();
    const rafId = typeof window !== 'undefined' && typeof window.requestAnimationFrame === 'function'
      ? window.requestAnimationFrame(updateScrollBounds)
      : null;

    const container = scrollContainerRef.current;
    let resizeObserver: ResizeObserver | null = null;
    if (container && typeof ResizeObserver !== 'undefined') {
      resizeObserver = new ResizeObserver(() => updateScrollBounds());
      resizeObserver.observe(container);
    }
    window.addEventListener('resize', updateScrollBounds);

    return () => {
      if (rafId !== null && typeof window.cancelAnimationFrame === 'function') {
        window.cancelAnimationFrame(rafId);
      }
      if (resizeObserver) resizeObserver.disconnect();
      window.removeEventListener('resize', updateScrollBounds);
    };
  }, [items.length, loading, error, updateScrollBounds]);

  const maybeLoadMoreHorizontal = (projectedScrollLeft?: number) => {
    if (!hasMoreHorizontal || loadingMoreHorizontal || !onLoadMoreHorizontal) return;
    const container = scrollContainerRef.current;
    if (!container) return;
    const scrollLeft = projectedScrollLeft ?? container.scrollLeft;
    const remaining = container.scrollWidth - scrollLeft - container.clientWidth;
    if (remaining <= 420) {
      onLoadMoreHorizontal();
    }
  };

  const handleScroll = (direction: 'left' | 'right') => {
    const container = scrollContainerRef.current;
    if (!container) return;
    const firstCard = container.querySelector('.discovery-card-wrapper') as HTMLElement | null;
    const cardStep = firstCard && firstCard.offsetWidth > 0 ? firstCard.offsetWidth + 14 : 174;
    // Scroll smoothly by ~3.5 cards per click
    const delta = Math.round(cardStep * 3.5);
    const scrollAmount = direction === 'left' ? -delta : delta;
    container.scrollBy({ left: scrollAmount, behavior: 'smooth' });
    if (direction === 'right') {
      maybeLoadMoreHorizontal(container.scrollLeft + scrollAmount);
    }
  };

  const handleTrackScroll = () => {
    updateScrollBounds();
    maybeLoadMoreHorizontal();
  };

  return (
    <section className="discovery-section" id={id} aria-label={title}>
      {/* Section Header */}
      <div className="discovery-header">
        <div className="discovery-title-group">
          {icon && <span className="discovery-icon">{icon}</span>}
          <h2 className="discovery-heading">{title}</h2>
        </div>

        <div className="discovery-actions">
          {onSeeAll && (
            <button
              type="button"
              className="discovery-btn-see-all"
              onClick={onSeeAll}
              aria-label={`${seeAllLabel} for ${title}`}
            >
              <span>{seeAllLabel}</span>
              <ArrowRight size={14} strokeWidth={2} />
            </button>
          )}
        </div>
      </div>

      {/* Row Content */}
      {loading ? (
        <div className="discovery-row-loading">
          <LoadingSkeleton count={6} />
        </div>
      ) : error ? (
        <div className="discovery-empty-state" role="alert">
          <p>{error}</p>
          {onRetry && (
            <button
              type="button"
              className="discovery-btn-see-all"
              onClick={onRetry}
              style={{ marginTop: '10px' }}
            >
              Retry
            </button>
          )}
        </div>
      ) : items.length === 0 ? (
        <div className="discovery-empty-state">
          <p>{emptyMessage}</p>
        </div>
      ) : (
        <div className="discovery-carousel-stage">
          <button
            type="button"
            className="discovery-nav-btn left"
            onClick={(e) => {
              e.stopPropagation();
              if (canScrollLeft) handleScroll('left');
            }}
            disabled={!canScrollLeft}
            aria-label={`Scroll ${title} left`}
          >
            <ChevronLeft size={22} strokeWidth={2.2} />
          </button>

          <div
            className="discovery-row-track"
            ref={scrollContainerRef}
            onScroll={handleTrackScroll}
          >
            {items.map((movie) => (
              <div key={`${id}-card-${movie.id}`} className="discovery-card-wrapper">
                <ContentCard
                  movie={movie}
                  onSelect={onSelectMovie}
                  upgradeBadge={isUpgradeRow ? (movie.latest_quality_transition || movie.upgradeBadge || 'HD UPGRADE') : undefined}
                />
              </div>
            ))}
            {loadingMoreHorizontal && (
              <div className="discovery-card-wrapper" aria-label={`Loading more ${title}`}>
                <LoadingSkeleton count={2} />
              </div>
            )}
          </div>

          <button
            type="button"
            className="discovery-nav-btn right"
            onClick={(e) => {
              e.stopPropagation();
              if (canScrollRight) handleScroll('right');
            }}
            disabled={!canScrollRight}
            aria-label={`Scroll ${title} right`}
          >
            <ChevronRight size={22} strokeWidth={2.2} />
          </button>
        </div>
      )}
    </section>
  );
};

