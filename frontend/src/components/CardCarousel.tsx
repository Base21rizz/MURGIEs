import { useEffect, useState, type CSSProperties, type ReactNode } from 'react';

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

/** Constant card height for EVERY carousel on the page (24rem). */
const TRACK_HEIGHT_PX = 384;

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
  const scale = 1 - Math.min(abs, 3) * 0.12;
  const shift = offset * 64;
  const opacity = abs === 0 ? 1 : abs === 1 ? 0.45 : abs === 2 ? 0.2 : 0;
  return {
    transform: `translateX(calc(-50% + ${shift}%)) scale(${scale})`,
    opacity,
    filter: abs === 0 ? 'none' : `blur(${Math.min(abs * 1.5, 3)}px)`,
    zIndex: 30 - abs,
    pointerEvents: abs > VISIBLE_NEIGHBORS ? 'none' : 'auto',
    transition:
      'transform 650ms cubic-bezier(0.22, 1, 0.36, 1), opacity 650ms ease, filter 650ms ease',
  };
}

/**
 * A flash-card carousel: one big hero card in front, the remaining cards visible
 * small on the sides, sliding into focus one by one (auto-advance or click).
 * Every card is the SAME constant size and shows NO scrollbars.
 */
export function CardCarousel({ eyebrow, slides, autoAdvanceMs = 5000 }: CardCarouselProps) {
  const [index, setIndex] = useState(0);
  const [paused, setPaused] = useState(false);
  const count = slides.length;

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
      </div>

      {/* Flash-card track: CONSTANT height across all carousels; content is clipped
          to the card (never scrolls). The hero gets a cyan halo + ring. */}
      <div
        className="relative overflow-x-clip"
        style={{ height: `${TRACK_HEIGHT_PX}px` }}
      >
        {slides.map((slide, slideIndex) => {
          const offset = circularOffset(slideIndex, safeIndex, count);
          const isActive = offset === 0;
          return (
            <div
              key={slide.id}
              style={coverflowStyle(offset)}
              className={`absolute left-1/2 top-0 h-full w-[min(100%,50rem)] overflow-hidden ${isActive ? 'cursor-default' : 'cursor-pointer'}`}
              onClick={isActive ? undefined : () => setIndex(slideIndex)}
              title={isActive ? active.label : `Bring "${slide.label}" to the front`}
            >
              <div className="flex h-full flex-col [&>*]:flex-1">
                {slide.content}
              </div>
              {isActive && (
                <div
                  className="pointer-events-none absolute -inset-1 rounded-2xl ring-1 ring-cyan-300/40 shadow-[0_18px_70px_-16px_rgba(34,211,238,0.55),0_0_130px_-30px_rgba(34,211,238,0.4)]"
                  aria-hidden="true"
                />
              )}
            </div>
          );
        })}
      </div>
    </section>
  );
}
