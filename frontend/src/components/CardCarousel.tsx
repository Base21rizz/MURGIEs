import { useCallback, useEffect, useState, type CSSProperties, type ReactNode } from 'react';
import { ChevronLeft, ChevronRight } from 'lucide-react';

export interface CarouselSlide {
  id: string;
  label: string;
  content: ReactNode;
}

interface CardCarouselProps {
  /** Section name shown in the toolbar (e.g. "Operational telemetry"). */
  eyebrow: string;
  slides: ReadonlyArray<CarouselSlide>;
  /** Auto-advance interval in ms; 0 disables. Pauses while hovered or focused. */
  autoAdvanceMs?: number;
}

/** How many cards peek on each side of the active hero card. */
const VISIBLE_NEIGHBORS = 2;

/** Shortest signed distance around the ring of slides. */
function circularOffset(index: number, active: number, count: number): number {
  const raw = index - active;
  const half = count / 2;
  if (raw > half) return raw - count;
  if (raw < -half) return raw + count;
  return raw;
}

/**
 * Movie-site hero styling: the active card is full-size up front, each neighbour
 * is smaller, dimmer and slightly blurred as it waits to slide into focus.
 */
function coverflowStyle(offset: number): CSSProperties {
  const abs = Math.abs(offset);
  const scale = 1 - Math.min(abs, 3) * 0.14;
  const shift = offset * 62;
  const opacity = abs === 0 ? 1 : abs === 1 ? 0.55 : abs === 2 ? 0.28 : 0;
  return {
    transform: `translateX(calc(-50% + ${shift}%)) scale(${scale})`,
    opacity,
    filter: abs === 0 ? 'none' : `blur(${Math.min(abs * 1.2, 2.5)}px)`,
    zIndex: 30 - abs,
    pointerEvents: abs > VISIBLE_NEIGHBORS ? 'none' : 'auto',
    transition:
      'transform 650ms cubic-bezier(0.22, 1, 0.36, 1), opacity 650ms ease, filter 650ms ease',
  };
}

/**
 * A flash-card carousel: one big hero card in front, the remaining cards visible
 * small on the sides, sliding into focus one by one (auto-advance or click).
 */
export function CardCarousel({ eyebrow, slides, autoAdvanceMs = 5000 }: CardCarouselProps) {
  const [index, setIndex] = useState(0);
  const [paused, setPaused] = useState(false);
  const count = slides.length;

  const step = useCallback(
    (delta: number) => {
      setIndex((current) => (current + delta + count) % count);
    },
    [count],
  );

  useEffect(() => {
    if (!autoAdvanceMs || paused || count <= 1) return;
    const timer = window.setInterval(() => {
      setIndex((current) => (current + 1) % count);
    }, autoAdvanceMs);
    return () => window.clearInterval(timer);
  }, [autoAdvanceMs, paused, count]);

  if (!count) return null;
  const safeIndex = Math.min(index, count - 1);
  const active = slides[safeIndex];

  return (
    <section
      aria-label={`${eyebrow} flash-card carousel`}
      className="flex flex-col gap-2"
      onMouseEnter={() => setPaused(true)}
      onMouseLeave={() => setPaused(false)}
      onFocus={() => setPaused(true)}
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget)) setPaused(false);
      }}
    >
      <div className="top-hud flex flex-wrap items-center justify-between gap-2 rounded-xl border border-white/10 bg-[#0a0c10]/75 px-3.5 py-2 backdrop-blur-md">
        <div className="flex min-w-0 items-center gap-2.5">
          <p className="eyebrow shrink-0">{eyebrow}</p>
          <span className="hidden h-3.5 w-px bg-white/10 sm:inline-block" aria-hidden="true" />
          <p className="truncate text-xs font-semibold text-slate-200">{active.label}</p>
        </div>
        <div className="flex items-center gap-1.5">
          <div className="flex items-center gap-1" role="tablist" aria-label={`${eyebrow} slides`}>
            {slides.map((slide, slideIndex) => (
              <button
                key={slide.id}
                type="button"
                role="tab"
                aria-selected={slideIndex === safeIndex}
                aria-label={`Show ${slide.label}`}
                onClick={() => setIndex(slideIndex)}
                className={`h-1.5 rounded-full transition-all ${
                  slideIndex === safeIndex ? 'w-5 bg-cyan-300' : 'w-1.5 bg-white/20 hover:bg-white/40'
                }`}
              />
            ))}
          </div>
          <span className="mx-0.5 h-4 w-px bg-white/10" aria-hidden="true" />
          <button type="button" onClick={() => step(-1)} disabled={count <= 1} aria-label="Previous slide" className="icon-button h-7 w-7">
            <ChevronLeft aria-hidden="true" className="h-3.5 w-3.5" />
          </button>
          <button type="button" onClick={() => step(1)} disabled={count <= 1} aria-label="Next slide" className="icon-button h-7 w-7">
            <ChevronRight aria-hidden="true" className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>

      {/* Flash-card track: the active card is large up front; neighbours peek small and slide forward one by one. */}
      <div className="relative h-[18rem]">
        {slides.map((slide, slideIndex) => {
          const offset = circularOffset(slideIndex, safeIndex, count);
          const isActive = offset === 0;
          return (
            <div
              key={slide.id}
              style={coverflowStyle(offset)}
              className={`absolute left-1/2 top-0 h-full w-[min(100%,44rem)] ${isActive ? 'cursor-default' : 'cursor-pointer'}`}
              onClick={isActive ? undefined : () => setIndex(slideIndex)}
              title={isActive ? active.label : `Bring "${slide.label}" to the front`}
            >
              <div className="h-full overflow-y-auto scrollbar-subtle [&>*]:min-h-full">{slide.content}</div>
            </div>
          );
        })}
      </div>
    </section>
  );
}
