import { useEffect, useState, type RefObject } from "react";

export function useContainerWidth(
  target: HTMLElement | null | RefObject<HTMLElement | null>,
  fallbackWidth = 800,
): number {
  const [width, setWidth] = useState<number>(() => {
    if (typeof window !== "undefined" && window.innerWidth > 0) {
      return Math.max(300, Math.min(fallbackWidth, window.innerWidth - 24));
    }
    return fallbackWidth;
  });

  useEffect(() => {
    const el = target && "current" in target ? target.current : target;
    if (!el) return;

    const update = () => {
      const next = Math.round(el.getBoundingClientRect().width);
      if (next > 0) {
        setWidth((prev) => (Math.abs(prev - next) >= 2 ? next : prev));
      }
    };

    update();

    if (typeof ResizeObserver !== "undefined") {
      const ro = new ResizeObserver((entries) => {
        for (const entry of entries) {
          const next = Math.round(entry.contentRect.width);
          if (next > 0) {
            setWidth((prev) => (Math.abs(prev - next) >= 2 ? next : prev));
          }
        }
      });
      ro.observe(el);
      return () => ro.disconnect();
    }

    window.addEventListener("resize", update);
    return () => window.removeEventListener("resize", update);
  }, [target]);

  return width;
}

export function useMediaQuery(query: string): boolean {
  const [matches, setMatches] = useState<boolean>(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") {
      return false;
    }
    return window.matchMedia(query).matches;
  });

  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") return;
    const mql = window.matchMedia(query);
    const onChange = (e: MediaQueryListEvent) => setMatches(e.matches);
    setMatches(mql.matches);
    mql.addEventListener("change", onChange);
    return () => mql.removeEventListener("change", onChange);
  }, [query]);

  return matches;
}
