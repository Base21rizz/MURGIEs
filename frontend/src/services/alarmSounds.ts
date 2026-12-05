/**
 * Procedural "rope tension" alarm for the Cha-Bagan Ops AI ribbon stage.
 *
 * No audio assets — everything is synthesized with the Web Audio API:
 *  - a low tension thump (the rope taking the load),
 *  - a stick-slip sawtooth creak (fibers grinding as tension rises),
 *  - band-passed crackle noise (fibrous friction),
 *  - hazard adds a second detuned creak and a sharp "lock" snap at the end.
 *
 * Browsers only allow audio after a user gesture: call `armAudio()` on the
 * first pointer interaction, then `playTangleSound()` whenever a tangle starts.
 */

type Severity = 'incident' | 'hazard';

let ctx: AudioContext | null = null;
let lastPlayedAt = 0;
let muted = false;

/** Temporarily silence the alarm (e.g. silent baseline pushes from the builder). */
export function setAlarmMuted(value: boolean): void {
  muted = value;
}

function getContext(): AudioContext | null {
  try {
    if (!ctx) {
      const Ctor = window.AudioContext
        ?? (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
      if (!Ctor) return null;
      ctx = new Ctor();
    }
    if (ctx.state === 'suspended') void ctx.resume();
    return ctx;
  } catch {
    return null;
  }
}

/** Call once from a real user-gesture handler so later programmatic plays are allowed. */
export function armAudio(): void {
  getContext();
}

/** Rising-with-jitter curve — reads as "stick-slip" tension rather than a clean sweep. */
function tensionCurve(points: number, base: number, jitter: number, rise: number): Float32Array {
  const curve = new Float32Array(points);
  for (let i = 0; i < points; i += 1) {
    const t = i / (points - 1);
    curve[i] = base + rise * t * t + jitter * (Math.sin(t * 47) * 0.4 + (Math.random() * 2 - 1) * 0.6);
  }
  return curve;
}

/** Crackling amplitude envelope — bursts of friction, not a steady tone. */
function crackleCurve(points: number, floor: number, peak: number): Float32Array {
  const curve = new Float32Array(points);
  for (let i = 0; i < points; i += 1) {
    const t = i / (points - 1);
    const burst = Math.max(0, Math.sin(t * 26 + Math.random() * 0.6));
    curve[i] = floor + peak * burst * (0.55 + Math.random() * 0.45);
  }
  return curve;
}

export function playTangleSound(severity: Severity = 'incident'): void {
  if (muted) return;
  const audio = getContext();
  if (!audio || audio.state !== 'running') return;
  const now = performance.now();
  if (now - lastPlayedAt < 900) return; // debounce rapid incident→hazard flapping
  lastPlayedAt = now;

  const t0 = audio.currentTime + 0.02;
  const duration = severity === 'hazard' ? 1.9 : 1.35;
  const peakLevel = severity === 'hazard' ? 0.5 : 0.34;

  const master = audio.createGain();
  master.gain.setValueAtTime(0.0001, t0);
  master.gain.exponentialRampToValueAtTime(peakLevel, t0 + 0.08);
  master.gain.setValueAtTime(peakLevel, t0 + duration - 0.3);
  master.gain.exponentialRampToValueAtTime(0.0001, t0 + duration);
  master.connect(audio.destination);

  // 1. Low tension thump: the moment the rope takes the load.
  const thump = audio.createOscillator();
  thump.type = 'sine';
  thump.frequency.setValueAtTime(64, t0);
  thump.frequency.exponentialRampToValueAtTime(38, t0 + 0.28);
  const thumpGain = audio.createGain();
  thumpGain.gain.setValueAtTime(0.9, t0);
  thumpGain.gain.exponentialRampToValueAtTime(0.0001, t0 + 0.3);
  thump.connect(thumpGain).connect(master);
  thump.start(t0);
  thump.stop(t0 + 0.32);

  // 2. Stick-slip creak: fibers grinding as the tangle pulls tight.
  const creak = audio.createOscillator();
  creak.type = 'sawtooth';
  creak.frequency.setValueCurveAtTime(
    tensionCurve(48, severity === 'hazard' ? 90 : 110, 26, severity === 'hazard' ? 150 : 90),
    t0 + 0.05,
    duration * 0.75,
  );
  const creakFilter = audio.createBiquadFilter();
  creakFilter.type = 'bandpass';
  creakFilter.Q.value = 7;
  creakFilter.frequency.setValueAtTime(500, t0 + 0.05);
  creakFilter.frequency.linearRampToValueAtTime(1500, t0 + duration * 0.8);
  const creakGain = audio.createGain();
  creakGain.gain.setValueCurveAtTime(crackleCurve(64, 0.5, 1.0), t0 + 0.05, duration * 0.75);
  creak.connect(creakFilter).connect(creakGain).connect(master);
  creak.start(t0 + 0.05);
  creak.stop(t0 + 0.05 + duration * 0.75);

  // 3. Fibrous friction noise.
  const noiseBuffer = audio.createBuffer(1, Math.ceil(audio.sampleRate * duration), audio.sampleRate);
  const data = noiseBuffer.getChannelData(0);
  for (let i = 0; i < data.length; i += 1) data[i] = Math.random() * 2 - 1;
  const noise = audio.createBufferSource();
  noise.buffer = noiseBuffer;
  const noiseFilter = audio.createBiquadFilter();
  noiseFilter.type = 'bandpass';
  noiseFilter.frequency.value = severity === 'hazard' ? 1500 : 1100;
  noiseFilter.Q.value = 2.2;
  const noiseGain = audio.createGain();
  noiseGain.gain.setValueCurveAtTime(crackleCurve(48, 0.16, 0.5), t0, duration);
  noise.connect(noiseFilter).connect(noiseGain).connect(master);
  noise.start(t0);

  // 4. Hazard extras: a second detuned creak + a sharp lock snap near the end.
  if (severity === 'hazard') {
    const creak2 = audio.createOscillator();
    creak2.type = 'sawtooth';
    creak2.frequency.setValueCurveAtTime(tensionCurve(40, 140, 30, 170), t0 + 0.1, duration * 0.7);
    const filter2 = audio.createBiquadFilter();
    filter2.type = 'bandpass';
    filter2.Q.value = 8;
    filter2.frequency.value = 1900;
    const gain2 = audio.createGain();
    gain2.gain.setValueCurveAtTime(crackleCurve(48, 0.3, 0.8), t0 + 0.1, duration * 0.7);
    creak2.connect(filter2).connect(gain2).connect(master);
    creak2.start(t0 + 0.1);
    creak2.stop(t0 + 0.1 + duration * 0.7);

    const snap = audio.createOscillator();
    snap.type = 'square';
    snap.frequency.setValueAtTime(210, t0 + duration - 0.22);
    snap.frequency.exponentialRampToValueAtTime(70, t0 + duration - 0.05);
    const snapGain = audio.createGain();
    snapGain.gain.setValueAtTime(0.5, t0 + duration - 0.22);
    snapGain.gain.exponentialRampToValueAtTime(0.0001, t0 + duration - 0.02);
    snap.connect(snapGain).connect(master);
    snap.start(t0 + duration - 0.22);
    snap.stop(t0 + duration - 0.01);
  }

  // Release the graph after the tail.
  window.setTimeout(() => {
    try {
      master.disconnect();
    } catch {
      /* already torn down */
    }
  }, (duration + 0.3) * 1000);
}
