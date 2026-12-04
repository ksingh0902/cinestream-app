import React, { createContext, useContext, useState, useEffect, useCallback, useRef, ReactNode } from 'react';

export interface RouteMatch {
  matches: boolean;
  params: Record<string, string>;
}

export interface RouterContextType {
  path: string;
  search: string;
  navigate: (to: string, options?: { replace?: boolean; scroll?: boolean }) => void;
  back: () => void;
  matchRoute: (pattern: string) => RouteMatch;
}

const RouterContext = createContext<RouterContextType | null>(null);

/**
 * Matches a URL pathname against a parameterized pattern (e.g., '/movie/:movieId').
 */
export function matchRoutePattern(pattern: string, currentPath: string): RouteMatch {
  const patternParts = pattern.split('/').filter(Boolean);
  const pathParts = currentPath.split('/').filter(Boolean);

  if (patternParts.length !== pathParts.length) {
    return { matches: false, params: {} };
  }

  const params: Record<string, string> = {};
  for (let i = 0; i < patternParts.length; i++) {
    const p = patternParts[i];
    const actual = pathParts[i];
    if (p.startsWith(':')) {
      const paramName = p.slice(1);
      params[paramName] = decodeURIComponent(actual);
    } else if (p.toLowerCase() !== actual.toLowerCase()) {
      return { matches: false, params: {} };
    }
  }

  return { matches: true, params };
}

export const RouterProvider: React.FC<{ children: ReactNode }> = ({ children }) => {
  const [path, setPath] = useState<string>(() => {
    if (typeof window !== 'undefined') {
      return window.location.pathname || '/';
    }
    return '/';
  });

  const [search, setSearch] = useState<string>(() => {
    if (typeof window !== 'undefined') {
      return window.location.search || '';
    }
    return '';
  });

  // Track in-app navigation stack so Back on TV/mobile NEVER exits the website
  const historyStackRef = useRef<string[]>(
    typeof window !== 'undefined'
      ? [`${window.location.pathname || '/'}${window.location.search || ''}`]
      : ['/']
  );

  // Disable browser automatic mid-page scroll restoration and always scroll to top on Back/Forward
  useEffect(() => {
    if (typeof window === 'undefined') return;
    if ('scrollRestoration' in window.history) {
      try {
        window.history.scrollRestoration = 'manual';
      } catch {}
    }

    const scrollToTop = () => {
      if (typeof window.scrollTo === 'function') {
        window.scrollTo({ top: 0, left: 0, behavior: 'auto' });
      }
      if (typeof requestAnimationFrame === 'function') {
        requestAnimationFrame(() => {
          if (typeof window.scrollTo === 'function') {
            window.scrollTo({ top: 0, left: 0, behavior: 'auto' });
          }
        });
      }
    };

    const handlePopState = () => {
      // Ignore synthetic popstate triggered when PlayerModal cleans up its own sentinel history entry
      if ((window as any).__cinemyIgnoreNextPopstate) {
        (window as any).__cinemyIgnoreNextPopstate = false;
        return;
      }
      // While the player overlay is open, PlayerModal owns Back/popstate (Pause -> Close to previous page)
      if (document.body.classList.contains('watch-page')) {
        return;
      }
      const nextPath = window.location.pathname || '/';
      const nextSearch = window.location.search || '';
      const nextFull = `${nextPath}${nextSearch}`;
      if (historyStackRef.current.length > 1) {
        historyStackRef.current.pop();
      } else {
        historyStackRef.current = [nextFull];
      }
      setPath(nextPath);
      setSearch(nextSearch);
      scrollToTop();
    };

    window.addEventListener('popstate', handlePopState);
    return () => window.removeEventListener('popstate', handlePopState);
  }, []);

  const navigate = useCallback(
    (to: string, options: { replace?: boolean; scroll?: boolean } = {}) => {
      if (typeof window === 'undefined') return;

      const [targetPath, targetSearch = ''] = to.split('?');
      const normalizedPath = targetPath.startsWith('/') ? targetPath : `/${targetPath}`;
      const fullUrl = targetSearch ? `${normalizedPath}?${targetSearch}` : normalizedPath;

      if (options.replace) {
        window.history.replaceState({}, '', fullUrl);
        if (historyStackRef.current.length > 0) {
          historyStackRef.current[historyStackRef.current.length - 1] = fullUrl;
        } else {
          historyStackRef.current = [fullUrl];
        }
      } else {
        window.history.pushState({}, '', fullUrl);
        const top = historyStackRef.current[historyStackRef.current.length - 1];
        if (top !== fullUrl) {
          historyStackRef.current.push(fullUrl);
        }
      }

      setPath(normalizedPath);
      setSearch(targetSearch ? `?${targetSearch}` : '');

      if (options.scroll !== false) {
        window.scrollTo({ top: 0, left: 0, behavior: 'auto' });
      }
    },
    []
  );

  const back = useCallback(() => {
    if (typeof window === 'undefined') return;

    // Safe in-app back navigation: never call window.history.back() when at root or
    // when it could close the TV browser tab.
    if (historyStackRef.current.length > 1) {
      historyStackRef.current.pop();
      const prevUrl = historyStackRef.current[historyStackRef.current.length - 1] || '/';
      const [prevPath, prevSearch = ''] = prevUrl.split('?');
      window.history.replaceState({}, '', prevUrl);
      setPath(prevPath.startsWith('/') ? prevPath : `/${prevPath}`);
      setSearch(prevSearch ? `?${prevSearch}` : '');
      window.scrollTo({ top: 0, left: 0, behavior: 'auto' });
      return;
    }

    // If not already on Home, return to Home instead of exiting the site
    const currentPath = window.location.pathname || '/';
    if (currentPath !== '/') {
      historyStackRef.current = ['/'];
      window.history.replaceState({}, '', '/');
      setPath('/');
      setSearch('');
      window.scrollTo({ top: 0, left: 0, behavior: 'auto' });
    }
  }, []);

  const matchRoute = useCallback(
    (pattern: string) => matchRoutePattern(pattern, path),
    [path]
  );

  return (
    <RouterContext.Provider value={{ path, search, navigate, back, matchRoute }}>
      {children}
    </RouterContext.Provider>
  );
};

export function useRouter(): RouterContextType {
  const ctx = useContext(RouterContext);
  if (!ctx) {
    throw new Error('useRouter must be used within a RouterProvider');
  }
  return ctx;
}

