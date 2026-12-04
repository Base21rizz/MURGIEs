import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { ChevronLeft, ChevronRight } from 'lucide-react';

export interface CarouselSlide {
  id: string;
  label: string;
  content: ReactNode;
}

interface CardCarouselProps {
  /** Section name shown as the deck caption (e.g. "Operational telemetry"). */
  eyebrow: string;
  slides: ReadonlyArray<CarouselSlide>;
  /** Auto-advance interval in ms; 0 disables. Pauses while hovered, dragged, or reduced-motion. */
  autoAdvanceMs?: number;
}

/** Constant deck height shared by every carousel on the page. */
const TRACK_HEIGHT_PX = 384;
/** Spring tuning: continuous rAF integration, no CSS transitions. */
const SPRING_STIFFNESS = 190;
const SPRING_DAMPING = 24;
/** Depth fan profile. */
const SCALE_FALLOFF = 0.865;
const SPACING_PX = 210;
const SPACING_POWER = 0.74; // nonlinear: cards tuck tighter the deeper they sit
const CASCADE_Y_PX = 16;
const ROT_Y_DEG = 9;
const FAN_HIDE_LIMIT = 3.4; // cards deeper than this are fully hidden
const DRAG_THRESHOLD_PX = 8;

const clamp = (value: number, min: number, max: number): number => Math.min(max, Math.max(min, value));

/**
 * A 3D depth-deck card fan: the active card sits razor-sharp at full scale while
 * neighbors fan symmetrically behind it with progressive scale drop-off, depth
 * blur and a downward cascade. Position is a continuous float driven by a
 * critically-damped rAF spring that writes transforms straight to card DOM refs
 * (zero React re-renders per frame; the loop parks itself when settled).
 */
export function CardCarousel({ eyebrow, slides, autoAdvanceMs = 5000 }: CardCarouselProps) {
  const count = slides.length;
  const [activeIdx, setActiveIdx] = useState(0);
  const [hovering, setHovering] = useState(false);

  // Continuous spring state (floats — never rounded during motion).
  const posRef = useRef(0);
  const velRef = useRef(0);
  const targetRef = useRef(0);
  const rafRef = useRef(0);
  const runningRef = useRef(false);
  const lastTimeRef = useRef(0);
  const activeIdxRef = useRef(0);
  const reducedMotionRef = useRef(false);
  const suppressClickUntilRef = useRef(0);
  const wheelTimerRef = useRef(0);
  const dragRef = useRef({ active: false, moved: false, startX: 0, startPos: 0, lastX: 0, lastT: 0, vel: 0 });

  const cardRefs = useRef<Array<HTMLDivElement | null>>([]);
  const trackRef = useRef<HTMLDivElement | null>(null);
  const pillRef = useRef<HTMLDivElement | null>(null);

  /** Write transform/opacity/filter/zIndex/shadow + progress pill straight to the DOM. */
  const apply = useCallback(() => {
    const pos = posRef.current;
    for (let i = 0; i < count; i += 1) {
      const el = cardRefs.current[i];
      if (!el) continue;
      const d = i - pos;
      const abs = Math.abs(d);
      if (abs > FAN_HIDE_LIMIT) {
        el.style.visibility = 'hidden';
        el.style.opacity = '0';
        continue;
      }
      const sign = d < 0 ? -1 : 1;
      const scale = Math.pow(SCALE_FALLOFF, abs);
      const x = sign * SPACING_PX * Math.pow(abs, SPACING_POWER);
      const y = abs * CASCADE_Y_PX;
      const rotY = sign * Math.min(abs, 1.5) * ROT_Y_DEG;
      // Depth-of-field: 0 center -> 0.9px @±1 -> 2.5px @±2 -> 4.5px @±3.
      const blur = abs <= 1 ? 0.9 * abs : abs <= 2 ? 0.9 + 1.6 * (abs - 1) : 2.5 + 2.0 * (abs - 2);
      const opacity = abs <= 2 ? 1 : clamp(1 - (abs - 2) / 1.2, 0, 1);
      const depth = Math.min(abs, 1);

      el.style.visibility = 'visible';
      el.style.zIndex = String(100 - Math.round(abs * 10));
      el.style.opacity = opacity.toFixed(3);
      el.style.filter = blur < 0.05 ? 'none' : `blur(${blur.toFixed(2)}px)`;
      el.style.transform = `translate3d(calc(-50% + ${x.toFixed(1)}px), ${y.toFixed(1)}px, 0) rotateY(${rotY.toFixed(2)}deg) scale(${scale.toFixed(4)})`;
      el.style.boxShadow = `0 ${(18 + depth * 10).toFixed(0)}px ${(44 + depth * 30).toFixed(0)}px -18px rgba(0,0,0,${(0.55 + depth * 0.2).toFixed(2)}), 0 0 ${(34 * (1 - depth)).toFixed(0)}px rgba(34,211,238,${(0.32 * (1 - depth)).toFixed(2)})`;
    }
    // Progress pill glides continuously with the spring position.
    if (pillRef.current && count > 1) {
      pillRef.current.style.left = `${(clamp(pos, 0, count - 1) / count * 100).toFixed(2)}%`;
    }
    // One cheap React state update per integer slide change (arrows/aria/pill copy).
    const idx = Math.round(clamp(pos, 0, count - 1));
    if (idx !== activeIdxRef.current) {
      activeIdxRef.current = idx;
      setActiveIdx(idx);
    }
  }, [count]);

  /** Semi-implicit Euler integration of the damped spring (k≈190, c≈24). */
  const tick = useCallback((now: number) => {
    const dt = clamp((now - lastTimeRef.current) / 1000, 0.001, 0.032);
    lastTimeRef.current = now;
    const target = targetRef.current;
    const displacement = posRef.current - target;
    velRef.current += (-SPRING_STIFFNESS * displacement - SPRING_DAMPING * velRef.current) * dt;
    posRef.current = clamp(posRef.current + velRef.current * dt, -0.3, count - 1 + 0.3);
    apply();
    if (Math.abs(posRef.current - target) < 0.0015 && Math.abs(velRef.current) < 0.0015) {
      // Settled: park the loop so idle CPU is ~0%.
      posRef.current = target;
      velRef.current = 0;
      apply();
      runningRef.current = false;
      return;
    }
    rafRef.current = requestAnimationFrame(tick);
  }, [apply, count]);

  const ensureRunning = useCallback(() => {
    if (runningRef.current || reducedMotionRef.current) return;
    runningRef.current = true;
    lastTimeRef.current = performance.now();
    rafRef.current = requestAnimationFrame(tick);
  }, [tick]);

  /** Spring to an integer card (or an exact float target while wheeling). */
  const springTo = useCallback((idx: number) => {
    targetRef.current = clamp(idx, 0, Math.max(0, count - 1));
    if (reducedMotionRef.current) {
      posRef.current = targetRef.current;
      velRef.current = 0;
      apply();
      return;
    }
    ensureRunning();
  }, [apply, count, ensureRunning]);

  // Boot: initial paint + prefers-reduced-motion tracking + settle on slide-count change.
  useEffect(() => {
    const query = window.matchMedia('(prefers-reduced-motion: reduce)');
    reducedMotionRef.current = query.matches;
    const onMotionPreference = (event: MediaQueryListEvent) => {
      reducedMotionRef.current = event.matches;
      if (event.matches) springTo(Math.round(targetRef.current));
    };
    query.addEventListener('change', onMotionPreference);
    targetRef.current = clamp(targetRef.current, 0, Math.max(0, count - 1));
    posRef.current = clamp(posRef.current, 0, Math.max(0, count - 1));
    apply();
    return () => {
      query.removeEventListener('change', onMotionPreference);
      cancelAnimationFrame(rafRef.current);
      runningRef.current = false;
      window.clearTimeout(wheelTimerRef.current);
    };
  }, [apply, count, springTo]);

  // Auto-advance (paused on hover/drag/reduced-motion/hidden tab).
  useEffect(() => {
    if (!autoAdvanceMs || hovering || count <= 1) return;
    const timer = window.setInterval(() => {
      if (dragRef.current.active || document.hidden) return;
      springTo((activeIdxRef.current + 1) % count);
    }, autoAdvanceMs);
    return () => window.clearInterval(timer);
  }, [autoAdvanceMs, hovering, count, springTo]);

  // ---- Pointer drag / touch swipe with 1:1 tracking + momentum fling. ----
  const pxPerIndex = (): number => Math.max(120, (trackRef.current?.clientWidth ?? 700) * 0.5);

  const onPointerDown = useCallback((event: React.PointerEvent<HTMLDivElement>) => {
    if (event.pointerType === 'mouse' && event.button !== 0) return;
    dragRef.current = { active: true, moved: false, startX: event.clientX, startPos: posRef.current, lastX: event.clientX, lastT: performance.now(), vel: 0 };
  }, []);

  const onPointerMove = useCallback((event: React.PointerEvent<HTMLDivElement>) => {
    const drag = dragRef.current;
    if (!drag.active) return;
    const dx = event.clientX - drag.startX;
    if (!drag.moved && Math.abs(dx) < DRAG_THRESHOLD_PX) return;
    if (!drag.moved) {
      drag.moved = true;
      suppressClickUntilRef.current = performance.now() + 300;
      trackRef.current?.setPointerCapture(event.pointerId);
      setHovering(true); // hold auto-advance during a drag
    }
    const perIdx = pxPerIndex();
    const now = performance.now();
    const dt = Math.max(1, now - drag.lastT);
    drag.vel = ((drag.lastX - event.clientX) / perIdx) * (1000 / dt); // index units / s
    drag.lastX = event.clientX;
    drag.lastT = now;
    posRef.current = clamp(drag.startPos - dx / perIdx, -0.3, count - 1 + 0.3);
    targetRef.current = posRef.current;
    velRef.current = drag.vel;
    ensureRunning();
  }, [count, ensureRunning]);

  const onPointerUp = useCallback(() => {
    const drag = dragRef.current;
    if (!drag.active) return;
    drag.active = false;
    if (drag.moved) {
      // Velocity-based momentum fling, then the spring settles on the nearest card.
      springTo(Math.round(posRef.current + velRef.current * 0.15));
    }
  }, [springTo]);

  const onCardClick = useCallback((index: number) => {
    if (performance.now() < suppressClickUntilRef.current) return; // drag, not a tap
    if (Math.abs(index - posRef.current) < 0.4) return; // active card: let its content handle clicks
    springTo(index);
  }, [springTo]);

  // Horizontal trackpad / wheel: continuous gliding target, snap when idle.
  const onWheel = useCallback((event: React.WheelEvent<HTMLDivElement>) => {
    if (count <= 1) return;
    const delta = Math.abs(event.deltaX) > Math.abs(event.deltaY) ? event.deltaX : 0;
    if (!delta) return; // vertical wheel keeps page scroll
    event.preventDefault();
    targetRef.current = clamp(targetRef.current + delta / pxPerIndex(), 0, count - 1);
    ensureRunning();
    window.clearTimeout(wheelTimerRef.current);
    wheelTimerRef.current = window.setTimeout(() => springTo(Math.round(targetRef.current)), 160);
  }, [count, ensureRunning, springTo]);

  const onKeyDown = useCallback((event: React.KeyboardEvent<HTMLDivElement>) => {
    if (event.key === 'ArrowLeft') { event.preventDefault(); springTo(activeIdxRef.current - 1); }
    if (event.key === 'ArrowRight') { event.preventDefault(); springTo(activeIdxRef.current + 1); }
  }, [springTo]);

  const onBarJump = useCallback((event: React.MouseEvent<HTMLDivElement>) => {
    if (count <= 1) return;
    const rect = event.currentTarget.getBoundingClientRect();
    const fraction = clamp((event.clientX - rect.left) / rect.width, 0, 1);
    springTo(Math.round(fraction * (count - 1)));
  }, [count, springTo]);

  if (!count) return null;
  const atStart = activeIdx <= 0;
  const atEnd = activeIdx >= count - 1;

  return (
    <section
      aria-label={`${eyebrow} card deck`}
      className="flex flex-col gap-2"
      onMouseEnter={() => setHovering(true)}
      onMouseLeave={() => setHovering(false)}
    >
      <p className="eyebrow text-center">{eyebrow}</p>

      <div className="relative">
        {/* Floating circular navigation arrows */}
        <button
          type="button"
          onClick={() => springTo(activeIdxRef.current - 1)}
          disabled={atStart}
          aria-label="Previous card"
          className="absolute left-0 top-1/2 z-[120] flex h-11 w-11 -translate-y-1/2 items-center justify-center rounded-full border border-white/10 bg-[#0a0c10]/80 text-slate-200 shadow-2xl backdrop-blur-md transition hover:border-white/25 hover:bg-[#0a0c10] disabled:cursor-not-allowed disabled:opacity-25"
        >
          <ChevronLeft aria-hidden="true" className="h-5 w-5" />
        </button>
        <button
          type="button"
          onClick={() => springTo(activeIdxRef.current + 1)}
          disabled={atEnd}
          aria-label="Next card"
          className="absolute right-0 top-1/2 z-[120] flex h-11 w-11 -translate-y-1/2 items-center justify-center rounded-full border border-white/10 bg-[#0a0c10]/80 text-slate-200 shadow-2xl backdrop-blur-md transition hover:border-white/25 hover:bg-[#0a0c10] disabled:cursor-not-allowed disabled:opacity-25"
        >
          <ChevronRight aria-hidden="true" className="h-5 w-5" />
        </button>

        {/* Depth-deck stage */}
        <div
          ref={trackRef}
          className="relative mx-auto h-[384px] w-[calc(100%-7rem)] max-w-[1500px] cursor-grab touch-pan-y select-none overflow-x-clip [perspective:1600px] active:cursor-grabbing"
          style={{ height: `${TRACK_HEIGHT_PX}px` }}
          onPointerDown={onPointerDown}
          onPointerMove={onPointerMove}
          onPointerUp={onPointerUp}
          onPointerCancel={onPointerUp}
          onWheel={onWheel}
          onKeyDown={onKeyDown}
          tabIndex={0}
          role="group"
          aria-label={`${eyebrow} — card ${activeIdx + 1} of ${count}`}
        >
          {slides.map((slide, index) => (
            <div
              key={slide.id}
              ref={(el) => { cardRefs.current[index] = el; }}
              onClick={() => onCardClick(index)}
              className="absolute left-1/2 top-0 flex h-full w-[min(100%,46rem)] cursor-pointer flex-col overflow-hidden rounded-[28px] border border-white/10 bg-[#0a0c10]/[0.88] backdrop-blur-xl will-change-transform"
              style={{ willChange: 'transform, opacity, filter' }}
            >
              {/* Top centered uppercase title */}
              <p className="shrink-0 pt-3.5 text-center text-[0.7rem] font-bold uppercase tracking-[0.24em] text-slate-200">
                {slide.label}
              </p>
              {/* Rich central content area */}
              <div className="flex min-h-0 flex-1 flex-col px-4 pt-1 [&>*]:flex-1">
                {slide.content}
              </div>
              {/* Bottom action pill */}
              <div className="flex shrink-0 justify-center pb-3 pt-1.5">
                <span className="rounded-full border border-white/10 bg-white/[0.08] px-4 py-1.5 text-[0.62rem] font-semibold uppercase tracking-wider text-slate-200 backdrop-blur-md">
                  {index === activeIdx ? 'Viewing' : 'Bring to front'}
                </span>
              </div>
            </div>
          ))}
        </div>
      </div>

      {/* Thin bottom progress bar with a gliding indicator pill */}
      {count > 1 && (
        <div
          className="relative mx-auto h-[3px] w-56 cursor-pointer rounded-full bg-white/10"
          onClick={onBarJump}
          role="scrollbar"
          aria-label={`${eyebrow} deck position`}
          aria-valuemin={1}
          aria-valuemax={count}
          aria-valuenow={activeIdx + 1}
        >
          <div
            ref={pillRef}
            className="absolute top-0 h-full rounded-full bg-cyan-300"
            style={{ width: `${100 / count}%`, left: '0%' }}
          />
        </div>
      )}
    </section>
  );
}
