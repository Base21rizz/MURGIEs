import { useEffect, useRef, type ReactElement } from 'react';
import * as THREE from 'three';

export type RibbonVisualState = 'normal' | 'incident' | 'resolved' | 'hazard';

export interface RibbonStats {
  rendererMode: 'WebGL' | '2D Fallback' | 'CSS Fallback';
  fps: number;
}

interface ChromeRibbonsCanvasProps {
  state: RibbonVisualState;
  onStats?: (stats: RibbonStats) => void;
}

interface RibbonMotionState {
  tangle: number;
  tension: number;
  speed: number;
  lockMotion: number;
  tint: [number, number, number];
  keyColor: [number, number, number];
  rimColor: [number, number, number];
  fillColor: [number, number, number];
}

/**
 * Cha-Bagan Ops AI — 3D Chrome Ribbons background (fixed "Neon" revision).
 * - Three glossy liquid-chrome cylindrical tubes sweeping across the viewport.
 * - Analytically collision-free 3-strand braid with deterministic Bishop frames.
 * - Clean, drift-free state transitions: Normal -> Incident -> Resolved -> Hazard.
 * - Automatic Z-sorted HTML5 2D Canvas fallback if WebGL is unavailable.
 */
const STATES: Record<RibbonVisualState, RibbonMotionState> = {
  // Bluish-white liquid chrome: cool silver with a blue rim, like the previous revision.
  normal: {
    tangle: 0.0,
    tension: 0.0,
    speed: 0.65,
    lockMotion: 0.0,
    tint: [0.92, 0.96, 1.0],
    keyColor: [0.9, 0.94, 1.0],
    rimColor: [0.57, 0.73, 1.0],
    fillColor: [0.32, 0.4, 0.54],
  },
  // Warm amber-chrome sheen with the strands pulled into a bounded braid.
  incident: {
    tangle: 1.0,
    tension: 0.18,
    speed: 1.15,
    lockMotion: 0.0,
    tint: [0.96, 0.86, 0.74],
    keyColor: [1.0, 0.92, 0.82],
    rimColor: [1.0, 0.58, 0.16],
    fillColor: [0.36, 0.16, 0.05],
  },
  // Brief cool emerald reflection, settles back to chrome after the hold period.
  resolved: {
    tangle: 0.0,
    tension: 0.0,
    speed: 0.68,
    lockMotion: 0.0,
    tint: [0.88, 0.96, 0.93],
    keyColor: [0.96, 1.0, 0.98],
    rimColor: [0.22, 0.88, 0.62],
    fillColor: [0.08, 0.24, 0.18],
  },
  // Crimson-lit liquid chrome with a tense, stressed central braid.
  hazard: {
    tangle: 1.0,
    tension: 0.22,
    speed: 0.55,
    lockMotion: 0.55,
    tint: [0.92, 0.34, 0.34],
    keyColor: [1.0, 0.34, 0.34],
    rimColor: [1.0, 0.12, 0.18],
    fillColor: [0.52, 0.04, 0.06],
  },
};

const TAU = Math.PI * 2;
/**
 * Active horizontal span in world units. Recomputed on every resize so the strand
 * endpoints always sit BEYOND the left/right frame edges — the tubes appear to run
 * edge-to-edge and their start/end caps are never visible inside the box.
 */
let activeSpanX = 17.5;
const CALM_RADIUS = 1.32;
// Chord distance = 0.68 * sqrt(3) = 1.18 >> max combined radii (0.65): zero interpenetration.
const BRAID_RADIUS = 0.68;
// Smooth bounded twist -> zero kinks or creases.
const MAX_TURNS = 1.85;

const TUBE_CONFIGS = [
  // Exact 120-degree angular spacing (60deg, 180deg, 300deg) -> Top, Middle, Bottom lanes.
  { radius: 0.34, theta0: Math.PI / 3 },
  { radius: 0.31, theta0: Math.PI },
  { radius: 0.28, theta0: (5 * Math.PI) / 3 },
] as const;

const TANH_EDGE = Math.tanh(2.1);

const TUBULAR_SEGMENTS = 96;
const RADIAL_SEGMENTS = 20;
const RING_COUNT = TUBULAR_SEGMENTS + 1;
const RADIAL_STRIDE = RADIAL_SEGMENTS + 1;

// Precomputed unit-circle lookup tables for fast cross-section generation.
const COS_TABLE = new Float32Array(RADIAL_STRIDE);
const SIN_TABLE = new Float32Array(RADIAL_STRIDE);
for (let j = 0; j <= RADIAL_SEGMENTS; j += 1) {
  const theta = (j / RADIAL_SEGMENTS) * TAU;
  COS_TABLE[j] = Math.cos(theta);
  SIN_TABLE[j] = Math.sin(theta);
}

// Per-tube metallic base shades, multiplied by the live state tint each frame.
// Bluish-white chrome tones (cool silver -> blue-grey) matching the previous revision.
const BASE_SHADES: ReadonlyArray<readonly [number, number, number]> = [
  [0.85, 0.9, 0.99],
  [0.68, 0.75, 0.89],
  [0.5, 0.57, 0.73],
];

function lerp(a: number, b: number, t: number): number {
  return a + (b - a) * t;
}

function lerpRGB(current: [number, number, number], target: readonly [number, number, number], t: number): void {
  current[0] = lerp(current[0], target[0], t);
  current[1] = lerp(current[1], target[1], t);
  current[2] = lerp(current[2], target[2], t);
}

interface StrandPoint {
  x: number;
  y: number;
  z: number;
}

/**
 * Evaluates a 3D point on strand `tubeIdx` at normalized `u` in [0, 1].
 * - Strictly linear X(u) never folds back or pinches.
 * - Exact 120deg spacing around a shared centerline guarantees zero interpenetration.
 * - All phase inputs wrap smoothly modulo 2*PI with integer multipliers (zero jumps).
 */
function evaluateStrandPoint(
  tubeIdx: number,
  u: number,
  flowPhaseY: number,
  flowPhaseZ: number,
  errorPhase: number,
  tangle: number,
  tension: number,
  out: StrandPoint,
): void {
  const cfg = TUBE_CONFIGS[tubeIdx];
  const centerDist = (u - 0.5) * 2.0; // -1 to 1
  const env = Math.exp(-centerDist * centerDist * 2.4);

  // Shared smooth undulating centerline spine.
  const calmY = Math.sin(u * Math.PI * 1.6 - flowPhaseY) * 0.62;
  const calmZ = Math.cos(u * Math.PI * 1.2 - flowPhaseZ) * 0.42;

  // Bounded organic tension on the shared spine only (preserves exact inter-tube clearance).
  const stressY = Math.sin(u * Math.PI * 2.4 - errorPhase * 2.0) * tension * env;
  const stressZ = Math.cos(u * Math.PI * 2.0 + errorPhase) * (tension * 0.8) * env;

  // Smoothly pull separated lanes inward in the center (1.32 -> 0.68).
  const r = lerp(CALM_RADIUS, BRAID_RADIUS, tangle * env);

  // Smooth monotonic S-curve twist (bounded at 1.85 turns) + gentle breathing.
  const sCurve = 0.5 + 0.5 * (Math.tanh((u - 0.5) * 4.2) / TANH_EDGE);
  const breath = Math.sin(errorPhase) * 0.32 * env * tangle;
  const twist = tangle * sCurve * MAX_TURNS * TAU + breath;

  const angle = cfg.theta0 + twist;

  out.x = (u - 0.5) * activeSpanX;
  out.y = calmY + stressY + Math.sin(angle) * r;
  out.z = calmZ + stressZ + Math.cos(angle) * r;
}

/** A transparent, studio-lit chrome sculpture; only its motion and lighting react to state. */
export function ChromeRibbonsCanvas({ state, onStats }: ChromeRibbonsCanvasProps): ReactElement {
  const containerRef = useRef<HTMLDivElement>(null);
  const stateRef = useRef<RibbonVisualState>(state);
  stateRef.current = state;
  const onStatsRef = useRef(onStats);
  onStatsRef.current = onStats;

  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;

    const SRGB = THREE.SRGBColorSpace;
    const motionQuery = window.matchMedia('(prefers-reduced-motion: reduce)');
    let reducedMotion = motionQuery.matches;
    let active = true;
    let frameId = 0;
    let lastTime = performance.now();

    // Smoothly interpolated physical & lighting parameters.
    const anim: RibbonMotionState = {
      tangle: 0,
      tension: 0,
      speed: 0.65,
      lockMotion: 0,
      tint: [...STATES.normal.tint] as [number, number, number],
      keyColor: [...STATES.normal.keyColor] as [number, number, number],
      rimColor: [...STATES.normal.rimColor] as [number, number, number],
      fillColor: [...STATES.normal.fillColor] as [number, number, number],
    };

    // Subtle pointer parallax.
    const pointer = { x: 0, y: 0, targetX: 0, targetY: 0 };
    const onMouseMove = (event: MouseEvent) => {
      pointer.targetX = (event.clientX / window.innerWidth - 0.5) * 2;
      pointer.targetY = (event.clientY / window.innerHeight - 0.5) * 2;
    };

    let useWebGL = false;
    let renderer: THREE.WebGLRenderer | null = null;
    let environmentTarget: THREE.WebGLRenderTarget | null = null;
    let scene: THREE.Scene | null = null;
    let camera: THREE.PerspectiveCamera | null = null;
    let keyLight: THREE.DirectionalLight | null = null;
    let rimLight: THREE.PointLight | null = null;
    let fillLight: THREE.PointLight | null = null;
    const tubeMeshes: THREE.Mesh[] = [];
    const tubeMaterials: THREE.MeshPhysicalMaterial[] = [];
    const tubeGeometries: THREE.BufferGeometry[] = [];

    // Scratch vectors for zero-allocation deterministic Parallel-Transport (Bishop) frames.
    let ringPts: THREE.Vector3[] | null = null;
    let ringTangents: THREE.Vector3[] | null = null;
    let vRefUp: THREE.Vector3 | null = null;
    let vNormal: THREE.Vector3 | null = null;
    let vBinormal: THREE.Vector3 | null = null;
    let vAxis: THREE.Vector3 | null = null;
    let vCross: THREE.Vector3 | null = null;

    // 2D fallback state.
    const FALLBACK_SAMPLES = 48;
    let canvas2d: HTMLCanvasElement | null = null;
    let ctx2d: CanvasRenderingContext2D | null = null;
    const fallbackPts: StrandPoint[][] = TUBE_CONFIGS.map(() =>
      Array.from({ length: FALLBACK_SAMPLES }, (): StrandPoint => ({ x: 0, y: 0, z: 0 })),
    );
    interface FallbackSegment {
      tubeIdx: number;
      x0: number;
      y0: number;
      x1: number;
      y1: number;
      zAvg: number;
    }
    const fallbackSegments: FallbackSegment[] = [];

    let rendererMode: RibbonStats['rendererMode'] = 'CSS Fallback';

    /** Generates a crisp dark studio reflection map with bright overhead softbox strips. */
    const createStudioEnvMap = (webglRenderer: THREE.WebGLRenderer): THREE.WebGLRenderTarget => {
      const pmrem = new THREE.PMREMGenerator(webglRenderer);

      const envScene = new THREE.Scene();
      envScene.background = new THREE.Color(0x02030a);

      // Bright overhead cool-white softbox strip (glossy blue-white upper highlight on chrome).
      const topStrip = new THREE.Mesh(
        new THREE.PlaneGeometry(24, 5),
        new THREE.MeshBasicMaterial({ color: 0xeaf4ff, side: THREE.DoubleSide }),
      );
      topStrip.position.set(0, 9, 2);
      topStrip.rotation.x = Math.PI / 2.2;
      envScene.add(topStrip);

      // Secondary soft steel-blue side reflector.
      const sideStrip = new THREE.Mesh(
        new THREE.PlaneGeometry(18, 3.5),
        new THREE.MeshBasicMaterial({ color: 0x8fb0d8, side: THREE.DoubleSide }),
      );
      sideStrip.position.set(-8, 3, 7);
      sideStrip.lookAt(0, 0, 0);
      envScene.add(sideStrip);

      // Subtle cool ice-blue back rim strip.
      const backStrip = new THREE.Mesh(
        new THREE.PlaneGeometry(22, 2.5),
        new THREE.MeshBasicMaterial({ color: 0xbdd3f0, side: THREE.DoubleSide }),
      );
      backStrip.position.set(4, -5, -8);
      backStrip.lookAt(0, 0, 0);
      envScene.add(backStrip);

      const envRT = pmrem.fromScene(envScene, 0.04);
      topStrip.geometry.dispose();
      (topStrip.material as THREE.Material).dispose();
      sideStrip.geometry.dispose();
      (sideStrip.material as THREE.Material).dispose();
      backStrip.geometry.dispose();
      (backStrip.material as THREE.Material).dispose();
      pmrem.dispose();
      return envRT;
    };

    /**
     * Pre-allocates a single reusable BufferGeometry per tube with static UVs and indices
     * so no geometry is ever allocated or disposed per frame.
     */
    const createPreallocatedTubeGeometry = (): THREE.BufferGeometry => {
      const vertexCount = RING_COUNT * RADIAL_STRIDE;
      const positions = new Float32Array(vertexCount * 3);
      const normals = new Float32Array(vertexCount * 3);
      const uvs = new Float32Array(vertexCount * 2);
      const indices = new Uint16Array(TUBULAR_SEGMENTS * RADIAL_SEGMENTS * 6);

      let uvIdx = 0;
      for (let i = 0; i < RING_COUNT; i += 1) {
        const u = i / TUBULAR_SEGMENTS;
        for (let j = 0; j < RADIAL_STRIDE; j += 1) {
          uvs[uvIdx] = u;
          uvs[uvIdx + 1] = j / RADIAL_SEGMENTS;
          uvIdx += 2;
        }
      }

      // Outward-facing CCW indices for right-handed (T, N, B = T x N) Bishop frames.
      let idx = 0;
      for (let i = 0; i < TUBULAR_SEGMENTS; i += 1) {
        const rowA = i * RADIAL_STRIDE;
        const rowB = (i + 1) * RADIAL_STRIDE;
        for (let j = 0; j < RADIAL_SEGMENTS; j += 1) {
          const a = rowA + j;
          const b = rowB + j;
          const c = rowB + j + 1;
          const d = rowA + j + 1;
          indices[idx] = a;
          indices[idx + 1] = d;
          indices[idx + 2] = b;
          indices[idx + 3] = d;
          indices[idx + 4] = c;
          indices[idx + 5] = b;
          idx += 6;
        }
      }

      const geom = new THREE.BufferGeometry();
      const posAttr = new THREE.BufferAttribute(positions, 3);
      const normAttr = new THREE.BufferAttribute(normals, 3);
      posAttr.setUsage(THREE.DynamicDrawUsage);
      normAttr.setUsage(THREE.DynamicDrawUsage);

      geom.setAttribute('position', posAttr);
      geom.setAttribute('normal', normAttr);
      geom.setAttribute('uv', new THREE.BufferAttribute(uvs, 2));
      geom.setIndex(new THREE.BufferAttribute(indices, 1));
      geom.boundingSphere = new THREE.Sphere(new THREE.Vector3(0, 0, 0), 16);
      return geom;
    };

    /**
     * Updates a tube's position and normal buffers in place using deterministic
     * Parallel-Transport (Bishop) frames — zero cross-frame carry-over, zero GC, zero pinch.
     */
    const updateBishopTubeGeometry = (
      tubeIdx: number,
      flowPhaseY: number,
      flowPhaseZ: number,
      errorPhase: number,
      tangle: number,
      tension: number,
    ): void => {
      if (!ringPts || !ringTangents || !vRefUp || !vNormal || !vBinormal || !vAxis || !vCross) return;
      const radius = TUBE_CONFIGS[tubeIdx].radius;
      const geom = tubeGeometries[tubeIdx];
      const posAttr = geom.attributes.position as THREE.BufferAttribute;
      const normAttr = geom.attributes.normal as THREE.BufferAttribute;
      const posArr = posAttr.array as Float32Array;
      const normArr = normAttr.array as Float32Array;

      // 1. Sample exact analytical strand centerline across all rings.
      for (let k = 0; k < RING_COUNT; k += 1) {
        evaluateStrandPoint(
          tubeIdx,
          k / TUBULAR_SEGMENTS,
          flowPhaseY,
          flowPhaseZ,
          errorPhase,
          tangle,
          tension,
          ringPts[k],
        );
      }

      // 2. Compute smooth unit tangents via central differences.
      for (let k = 0; k < RING_COUNT; k += 1) {
        const prev = ringPts[k > 0 ? k - 1 : 0];
        const next = ringPts[k < RING_COUNT - 1 ? k + 1 : RING_COUNT - 1];
        ringTangents[k].subVectors(next, prev).normalize();
      }

      // 3. Deterministic initial frame at k = 0 orthogonal to T[0] using fixed world-up (0, 1, 0).
      const t0 = ringTangents[0];
      const dot0 = vRefUp.dot(t0);
      vNormal
        .set(vRefUp.x - dot0 * t0.x, vRefUp.y - dot0 * t0.y, vRefUp.z - dot0 * t0.z)
        .normalize();
      vBinormal.crossVectors(t0, vNormal).normalize();

      // 4. Propagate the Parallel-Transport (Bishop) frame ring-by-ring and write vertices + unit normals.
      for (let k = 0; k < RING_COUNT; k += 1) {
        const tk = ringTangents[k];

        if (k > 0) {
          const tPrev = ringTangents[k - 1];
          vAxis.crossVectors(tPrev, tk);
          const sinA = vAxis.length();

          if (sinA > 1e-6) {
            vAxis.multiplyScalar(1.0 / sinA);
            const cosA = Math.max(-1.0, Math.min(1.0, tPrev.dot(tk)));
            const oneMinusCos = 1.0 - cosA;

            vCross.crossVectors(vAxis, vNormal);
            const axisDotN = vAxis.dot(vNormal);
            vNormal.set(
              vNormal.x * cosA + vCross.x * sinA + vAxis.x * axisDotN * oneMinusCos,
              vNormal.y * cosA + vCross.y * sinA + vAxis.y * axisDotN * oneMinusCos,
              vNormal.z * cosA + vCross.z * sinA + vAxis.z * axisDotN * oneMinusCos,
            );
          }

          const drift = vNormal.dot(tk);
          vNormal
            .set(vNormal.x - drift * tk.x, vNormal.y - drift * tk.y, vNormal.z - drift * tk.z)
            .normalize();
          vBinormal.crossVectors(tk, vNormal).normalize();
        }

        const p = ringPts[k];
        const baseOffset = k * RADIAL_STRIDE * 3;
        const nxBase = vNormal.x;
        const nyBase = vNormal.y;
        const nzBase = vNormal.z;
        const bxBase = vBinormal.x;
        const byBase = vBinormal.y;
        const bzBase = vBinormal.z;

        for (let j = 0; j < RADIAL_STRIDE; j += 1) {
          const c = COS_TABLE[j];
          const s = SIN_TABLE[j];
          const rx = c * nxBase + s * bxBase;
          const ry = c * nyBase + s * byBase;
          const rz = c * nzBase + s * bzBase;

          const vx = p.x + radius * rx;
          const vy = p.y + radius * ry;
          const vz = p.z + radius * rz;

          const dx = vx - p.x;
          const dy = vy - p.y;
          const dz = vz - p.z;
          const invLen = 1.0 / (Math.hypot(dx, dy, dz) || 1.0);

          const o = baseOffset + j * 3;
          posArr[o] = vx;
          posArr[o + 1] = vy;
          posArr[o + 2] = vz;

          normArr[o] = dx * invLen;
          normArr[o + 1] = dy * invLen;
          normArr[o + 2] = dz * invLen;
        }
      }

      posAttr.needsUpdate = true;
      normAttr.needsUpdate = true;
    };

    const initWebGL = (): boolean => {
      try {
        if (typeof THREE === 'undefined') return false;
        renderer = new THREE.WebGLRenderer({ antialias: true, powerPreference: 'high-performance', alpha: true });
        renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.5));
        renderer.setClearColor(0x000000, 0);
        renderer.outputColorSpace = THREE.SRGBColorSpace;
        renderer.toneMapping = THREE.ACESFilmicToneMapping;
        renderer.toneMappingExposure = 1.12;
        renderer.domElement.style.display = 'block';
        renderer.domElement.style.width = '100%';
        renderer.domElement.style.height = '100%';
        container.appendChild(renderer.domElement);

        scene = new THREE.Scene();
        environmentTarget = createStudioEnvMap(renderer);
        scene.environment = environmentTarget.texture;

        camera = new THREE.PerspectiveCamera(36, 1, 0.1, 100);
        camera.position.set(0, 0, 11.2);

        // Pre-allocate Bishop-frame scratch vectors.
        ringPts = Array.from({ length: RING_COUNT }, () => new THREE.Vector3());
        ringTangents = Array.from({ length: RING_COUNT }, () => new THREE.Vector3());
        vRefUp = new THREE.Vector3(0, 1, 0);
        vNormal = new THREE.Vector3();
        vBinormal = new THREE.Vector3();
        vAxis = new THREE.Vector3();
        vCross = new THREE.Vector3();

        // Studio lights (punctual lights use modern candela units: distance^2 decay).
        scene.add(new THREE.AmbientLight(0x141b2e, 0.65));

        keyLight = new THREE.DirectionalLight(0xe5efff, 2.1);
        keyLight.position.set(2, 8, 7);
        scene.add(keyLight);

        rimLight = new THREE.PointLight(0xa8c8ff, 48, 30, 2);
        rimLight.position.set(-6, 4, 5);
        scene.add(rimLight);

        fillLight = new THREE.PointLight(0x51678a, 26, 28, 2);
        fillLight.position.set(6, -5, 4);
        scene.add(fillLight);

        const underLight = new THREE.DirectionalLight(0x1b2740, 0.8);
        underLight.position.set(0, -8, -4);
        scene.add(underLight);

        // Create 3 pre-allocated sleek dark-studio bluish-white chrome tube meshes.
        const shadeBase = [0xc5d0df, 0x9db3d0, 0x68788f];
        for (let i = 0; i < TUBE_CONFIGS.length; i += 1) {
          const mat = new THREE.MeshPhysicalMaterial({
            color: new THREE.Color(shadeBase[i]),
            metalness: 0.92,
            roughness: 0.11,
            clearcoat: 1.0,
            clearcoatRoughness: 0.06,
            reflectivity: 1.0,
            envMapIntensity: 1.4,
          });
          tubeMaterials.push(mat);

          const geom = createPreallocatedTubeGeometry();
          tubeGeometries.push(geom);

          const mesh = new THREE.Mesh(geom, mat);
          mesh.frustumCulled = false;
          scene.add(mesh);
          tubeMeshes.push(mesh);
        }

        return true;
      } catch (error) {
        console.warn('WebGL unavailable, falling back to 2D Canvas:', error);
        return false;
      }
    };

    const init2DFallback = (): boolean => {
      try {
        canvas2d = document.createElement('canvas');
        canvas2d.style.display = 'block';
        canvas2d.style.width = '100%';
        canvas2d.style.height = '100%';
        container.appendChild(canvas2d);
        ctx2d = canvas2d.getContext('2d');
        if (!ctx2d) return false;
        return true;
      } catch (error) {
        console.warn('2D Canvas unavailable, falling back to CSS:', error);
        return false;
      }
    };

    // Wrapped in a closure so TypeScript keeps the declared (not flow-narrowed) canvas types.
    const detach2DCanvas = (): void => {
      if (canvas2d) {
        canvas2d.remove();
        canvas2d = null;
      }
      ctx2d = null;
    };

    const resize2D = (): void => {
      if (!canvas2d || !ctx2d) return;
      const dpr = Math.min(window.devicePixelRatio || 1, 1.5);
      canvas2d.width = Math.floor(Math.max(1, container.clientWidth) * dpr);
      canvas2d.height = Math.floor(Math.max(1, container.clientHeight) * dpr);
      ctx2d.setTransform(dpr, 0, 0, dpr, 0, 0);
      // Mirror the WebGL framing: fixed vertical world height (8.5 units), span adapts to width.
      const w = Math.max(1, container.clientWidth);
      const h = Math.max(1, container.clientHeight);
      activeSpanX = 2 * (4.25 * (w / h) + 0.8);
    };

    const resize = (): void => {
      const width = Math.max(1, container.clientWidth);
      const height = Math.max(1, container.clientHeight);
      if (useWebGL && renderer && camera) {
        camera.aspect = width / height;
        camera.updateProjectionMatrix();
        // Fixed vertical framing; the horizontal span adapts to the box width so the
        // pipes always stick to the left/right edges with their ends out of frame.
        // Strand endpoints sit up to ~2.1 world-units off the z=0 plane (undulation
        // z ±0.42 + braid radius ±1.32 + tube radius ±0.34). A far-side endpoint
        // projects SMALLER under perspective, so the span is scaled up by the
        // worst-case depth ratio — caps stay out of frame at every strand phase.
        const tanHalfFov = Math.tan(((36 / 2) * Math.PI) / 180);
        const fitZ = 3.5 / tanHalfFov;
        camera.position.z = fitZ;
        const halfVisibleX = tanHalfFov * fitZ * camera.aspect;
        const maxDepth = 2.1;
        const depthScale = fitZ / (fitZ - maxDepth);
        activeSpanX = 2 * ((halfVisibleX + 0.8) * depthScale);
        renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.5));
        renderer.setSize(width, height, false);
      } else {
        resize2D();
      }
    };

    /** Z-sorted HTML5 2D Canvas fallback (if WebGL is unavailable). */
    const render2DFallback = (flowPhaseY: number, flowPhaseZ: number, errorPhase: number): void => {
      if (!ctx2d) return;
      const w = Math.max(1, container.clientWidth);
      const h = Math.max(1, container.clientHeight);
      ctx2d.fillStyle = '#000000';
      ctx2d.fillRect(0, 0, w, h);

      // Scale so the tube ends (at ±activeSpanX/2) sit just OUTSIDE the visible edges
      // (the 4% overshoot covers the round line caps and any sampled point wiggle).
      const scaleX = (w / activeSpanX) * 1.04;
      const scaleY = h / 8.5;
      const minDim = Math.min(w, h);

      // Evaluate analytical strands and Z-sort segments back-to-front.
      fallbackSegments.length = 0;
      for (let i = 0; i < TUBE_CONFIGS.length; i += 1) {
        const pts = fallbackPts[i];
        for (let s = 0; s < FALLBACK_SAMPLES; s += 1) {
          evaluateStrandPoint(
            i,
            s / (FALLBACK_SAMPLES - 1),
            flowPhaseY,
            flowPhaseZ,
            errorPhase,
            anim.tangle,
            anim.tension,
            pts[s],
          );
        }
        for (let s = 0; s < FALLBACK_SAMPLES - 1; s += 1) {
          const p0 = pts[s];
          const p1 = pts[s + 1];
          fallbackSegments.push({
            tubeIdx: i,
            x0: w * 0.5 + p0.x * scaleX,
            y0: h * 0.5 - p0.y * scaleY,
            x1: w * 0.5 + p1.x * scaleX,
            y1: h * 0.5 - p1.y * scaleY,
            zAvg: (p0.z + p1.z) * 0.5,
          });
        }
      }

      fallbackSegments.sort((a, b) => a.zAvg - b.zAvg);

      ctx2d.lineCap = 'round';
      ctx2d.lineJoin = 'round';

      for (let k = 0; k < fallbackSegments.length; k += 1) {
        const seg = fallbackSegments[k];
        const i = seg.tubeIdx;
        const depthScale = 0.88 + Math.max(-0.2, Math.min(0.25, seg.zAvg * 0.08));
        const thickness = TUBE_CONFIGS[i].radius * minDim * 0.145 * depthScale;
        const depthLight = 0.78 + Math.max(-0.22, Math.min(0.28, seg.zAvg * 0.12));

        const r = Math.min(255, Math.round(anim.tint[0] * (224 - i * 30) * depthLight));
        const g = Math.min(255, Math.round(anim.tint[1] * (232 - i * 32) * depthLight));
        const b = Math.min(255, Math.round(anim.tint[2] * (250 - i * 28) * depthLight));

        // Metallic tube body.
        ctx2d.beginPath();
        ctx2d.moveTo(seg.x0, seg.y0);
        ctx2d.lineTo(seg.x1, seg.y1);
        ctx2d.strokeStyle = `rgb(${Math.round(r * 0.42)}, ${Math.round(g * 0.42)}, ${Math.round(b * 0.44)})`;
        ctx2d.lineWidth = thickness;
        ctx2d.stroke();

        // Glossy specular upper highlight.
        const specOff = thickness * 0.17;
        ctx2d.beginPath();
        ctx2d.moveTo(seg.x0, seg.y0 - specOff);
        ctx2d.lineTo(seg.x1, seg.y1 - specOff);
        ctx2d.strokeStyle = `rgba(${r}, ${g}, ${b}, 0.9)`;
        ctx2d.lineWidth = thickness * 0.3;
        ctx2d.stroke();
      }
    };

    // ---- Boot: WebGL first, then 2D Canvas, then a static CSS backdrop. ----
    useWebGL = initWebGL();
    if (useWebGL) {
      rendererMode = 'WebGL';
    } else {
      if (init2DFallback()) {
        rendererMode = '2D Fallback';
        resize2D();
      } else {
        rendererMode = 'CSS Fallback';
        detach2DCanvas();
        container.style.background = 'radial-gradient(circle at 50% 45%, #1c2027 0%, #050507 62%)';
      }
    }
    onStatsRef.current?.({ rendererMode, fps: 0 });

    const resizeObserver = new ResizeObserver(resize);
    resizeObserver.observe(container);
    window.addEventListener('resize', resize);
    if (useWebGL) {
      window.addEventListener('mousemove', onMouseMove);
    }
    resize();

    const onMotionPreference = (event: MediaQueryListEvent) => {
      reducedMotion = event.matches;
    };
    motionQuery.addEventListener('change', onMotionPreference);

    // ---- Main animation loop & FPS counter. ----
    let flowPhaseY = 0;
    let flowPhaseZ = 0;
    let errorPhase = 0;
    let resolvedTimer = 0;
    let previousState = stateRef.current;
    let fpsFrames = 0;
    let fpsLastUpdate = performance.now();
    if (previousState === 'resolved') resolvedTimer = 0;

    const animate = (now: number): void => {
      if (!active || document.hidden) return;
      const dt = Math.min(0.05, Math.max(0.001, (now - lastTime) / 1000));
      lastTime = now;

      // Update the FPS badge every 400ms.
      fpsFrames += 1;
      if (now - fpsLastUpdate >= 400) {
        const fps = Math.round((fpsFrames * 1000) / (now - fpsLastUpdate));
        onStatsRef.current?.({ rendererMode, fps });
        fpsFrames = 0;
        fpsLastUpdate = now;
      }

      const activeState = stateRef.current;
      if (activeState !== previousState) {
        if (activeState === 'resolved') resolvedTimer = 0;
        previousState = activeState;
      }

      // Determine target state (in "resolved", settle the emerald glow back to pure chrome after 2.0s).
      const target = STATES[activeState];
      let targetTint: readonly [number, number, number] = target.tint;
      let targetRim: readonly [number, number, number] = target.rimColor;
      let targetFill: readonly [number, number, number] = target.fillColor;
      if (activeState === 'resolved') {
        resolvedTimer += dt;
        if (resolvedTimer > 2.0) {
          targetTint = STATES.normal.tint;
          targetRim = STATES.normal.rimColor;
          targetFill = STATES.normal.fillColor;
        }
      }

      // Smoothly interpolate all physical & lighting parameters.
      const smooth = reducedMotion ? 1 : 1 - Math.exp(-dt * 3.0);
      anim.tangle = lerp(anim.tangle, target.tangle, smooth);
      anim.tension = lerp(anim.tension, target.tension, smooth);
      anim.speed = lerp(anim.speed, target.speed, smooth);
      anim.lockMotion = lerp(anim.lockMotion, target.lockMotion, smooth);
      lerpRGB(anim.tint, targetTint, smooth);
      lerpRGB(anim.keyColor, target.keyColor, smooth);
      lerpRGB(anim.rimColor, targetRim, smooth);
      lerpRGB(anim.fillColor, targetFill, smooth);

      // Snap cleanly to exact zero when untangled & reset errorPhase so repeat incidents behave identically.
      if (target.tangle === 0 && anim.tangle < 0.0005) {
        anim.tangle = 0;
      }
      if (anim.tangle < 0.001) {
        errorPhase = 0;
      } else if (!reducedMotion) {
        errorPhase = (errorPhase + dt * (activeState === 'hazard' ? 1.8 : 2.2)) % TAU;
      }

      // Independently modulo-wrapped calm flow phases (seamless 2*PI wrap, zero float drift).
      if (!reducedMotion) {
        const flowStep = dt * anim.speed * (1.0 - anim.lockMotion * 0.5);
        flowPhaseY = (flowPhaseY + flowStep) % TAU;
        flowPhaseZ = (flowPhaseZ + flowStep * 0.7) % TAU;
      }

      if (useWebGL && renderer && scene && camera && keyLight && rimLight && fillLight) {
        // Subtle camera parallax.
        if (!reducedMotion) {
          pointer.x = lerp(pointer.x, pointer.targetX, dt * 3.0);
          pointer.y = lerp(pointer.y, pointer.targetY, dt * 3.0);
        }
        camera.position.x = pointer.x * 0.45;
        camera.position.y = -pointer.y * 0.28;
        camera.lookAt(0, 0, 0);

        // Update studio lights.
        keyLight.color.setRGB(anim.keyColor[0], anim.keyColor[1], anim.keyColor[2], SRGB);
        rimLight.color.setRGB(anim.rimColor[0], anim.rimColor[1], anim.rimColor[2], SRGB);
        fillLight.color.setRGB(anim.fillColor[0], anim.fillColor[1], anim.fillColor[2], SRGB);

        // Pulse the crimson rim intensity subtly in the Hazard state.
        const dangerPulse = activeState === 'hazard' ? Math.sin(now * 0.004) * 13 : 0;
        rimLight.intensity = (activeState === 'hazard' ? 78 : 48) + dangerPulse;

        // Update pre-allocated Bishop-frame tube buffers in place (zero GC, zero pinch).
        for (let i = 0; i < TUBE_CONFIGS.length; i += 1) {
          updateBishopTubeGeometry(i, flowPhaseY, flowPhaseZ, errorPhase, anim.tangle, anim.tension);

          // Update metallic tint per tube.
          tubeMaterials[i].color.setRGB(
            BASE_SHADES[i][0] * anim.tint[0],
            BASE_SHADES[i][1] * anim.tint[1],
            BASE_SHADES[i][2] * anim.tint[2],
            SRGB,
          );
        }

        renderer.render(scene, camera);
      } else {
        render2DFallback(flowPhaseY, flowPhaseZ, errorPhase);
      }

      frameId = requestAnimationFrame(animate);
    };

    const onVisibilityChange = () => {
      cancelAnimationFrame(frameId);
      if (!document.hidden && active) {
        lastTime = performance.now();
        frameId = requestAnimationFrame(animate);
      }
    };
    document.addEventListener('visibilitychange', onVisibilityChange);
    frameId = requestAnimationFrame(animate);

    return () => {
      active = false;
      cancelAnimationFrame(frameId);
      document.removeEventListener('visibilitychange', onVisibilityChange);
      motionQuery.removeEventListener('change', onMotionPreference);
      window.removeEventListener('mousemove', onMouseMove);
      window.removeEventListener('resize', resize);
      resizeObserver.disconnect();

      tubeGeometries.forEach((geometry) => geometry.dispose());
      tubeMaterials.forEach((material) => material.dispose());
      if (environmentTarget) {
        environmentTarget.dispose();
      }
      if (scene) {
        scene.environment = null;
        scene.clear();
      }
      if (renderer) {
        renderer.dispose();
        renderer.forceContextLoss();
        renderer.domElement.remove();
      }
      detach2DCanvas();
      container.style.background = '';
    };
  }, []);

  return <div ref={containerRef} className="absolute inset-0 h-full w-full pointer-events-none" aria-hidden="true" />;
}
