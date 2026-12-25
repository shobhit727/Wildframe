/**
 * Drawing helpers for the cast. Every shape is a closed ring of points, so an
 * outline can be made by swelling the ring unevenly: the line gets thick and
 * thin the way a brush does, instead of the constant width of an SVG stroke.
 */
export type Pt = readonly [number, number];

/** Seeded generator (mulberry32): the same title is always drawn the same way. */
export function random(seed: number): () => number {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

export function hash(text: string): number {
  let h = 2166136261;
  for (let i = 0; i < text.length; i++) h = Math.imul(h ^ text.charCodeAt(i), 16777619);
  return h >>> 0;
}

const r1 = (n: number) => Math.round(n * 10) / 10;

/** Smooth closed path through the ring (Catmull-Rom as cubic Béziers). */
export function path(ring: Pt[]): string {
  const n = ring.length;
  let d = `M${r1(ring[0][0])} ${r1(ring[0][1])}`;
  for (let i = 0; i < n; i++) {
    const p0 = ring[(i + n - 1) % n];
    const p1 = ring[i];
    const p2 = ring[(i + 1) % n];
    const p3 = ring[(i + 2) % n];
    d += `C${r1(p1[0] + (p2[0] - p0[0]) / 6)} ${r1(p1[1] + (p2[1] - p0[1]) / 6)} ${r1(p2[0] - (p3[0] - p1[0]) / 6)} ${r1(p2[1] - (p3[1] - p1[1]) / 6)} ${r1(p2[0])} ${r1(p2[1])}`;
  }
  return `${d}Z`;
}

/** Straight-edged closed path, for teeth, spikes and paper. */
export function polygon(ring: Pt[]): string {
  return `M${ring.map(([x, y]) => `${r1(x)} ${r1(y)}`).join('L')}Z`;
}

/** Superellipse ring; `pear` widens the bottom, `power` above 2 squares it off. */
export function blob(cx: number, cy: number, rx: number, ry: number, o: { pear?: number; power?: number; tilt?: number; n?: number } = {}): Pt[] {
  const { pear = 0, power = 2, tilt = 0, n = 18 } = o;
  const c = Math.cos(tilt);
  const s = Math.sin(tilt);
  return Array.from({ length: n }, (_, i) => {
    const a = (i / n) * Math.PI * 2;
    const k = (v: number) => Math.sign(v) * Math.abs(v) ** (2 / power);
    const y = k(Math.sin(a)) * ry;
    const x = k(Math.cos(a)) * rx * (1 + (pear * y) / ry);
    return [cx + x * c - y * s, cy + x * s + y * c] as const;
  });
}

/** A limb: a spine with a radius at each point, closed with round ends. */
export function limb(spine: Pt[], radii: number[]): Pt[] {
  const left: Pt[] = [];
  const right: Pt[] = [];
  spine.forEach(([x, y], i) => {
    const a = spine[Math.max(0, i - 1)];
    const b = spine[Math.min(spine.length - 1, i + 1)];
    const len = Math.hypot(b[0] - a[0], b[1] - a[1]) || 1;
    const nx = -(b[1] - a[1]) / len;
    const ny = (b[0] - a[0]) / len;
    const r = radii[Math.min(i, radii.length - 1)];
    left.push([x + nx * r, y + ny * r]);
    right.unshift([x - nx * r, y - ny * r]);
  });
  const tip = (at: Pt, from: Pt, r: number): Pt => {
    const len = Math.hypot(at[0] - from[0], at[1] - from[1]) || 1;
    return [at[0] + ((at[0] - from[0]) / len) * r, at[1] + ((at[1] - from[1]) / len) * r];
  };
  const last = spine.length - 1;
  return [
    ...left,
    tip(spine[last], spine[last - 1], radii[radii.length - 1]),
    ...right,
    tip(spine[0], spine[1], radii[0]),
  ];
}

/** Points along a quadratic curve. */
export function bend(a: Pt, via: Pt, b: Pt, n = 6): Pt[] {
  return Array.from({ length: n }, (_, i) => {
    const t = i / (n - 1);
    const u = 1 - t;
    return [u * u * a[0] + 2 * u * t * via[0] + t * t * b[0], u * u * a[1] + 2 * u * t * via[1] + t * t * b[1]] as const;
  });
}

/** Swell the ring outwards by an uneven amount. */
export function swell(ring: Pt[], width: number, rand: () => number): Pt[] {
  const n = ring.length;
  let area = 0;
  for (let i = 0; i < n; i++) {
    const [x1, y1] = ring[i];
    const [x2, y2] = ring[(i + 1) % n];
    area += x1 * y2 - x2 * y1;
  }
  const side = area > 0 ? 1 : -1;
  return ring.map(([x, y], i) => {
    const a = ring[(i + n - 1) % n];
    const b = ring[(i + 1) % n];
    const len = Math.hypot(b[0] - a[0], b[1] - a[1]) || 1;
    // Heavier underneath, where a brush would press.
    const ny = (-(b[0] - a[0]) / len) * side;
    const nx = ((b[1] - a[1]) / len) * side;
    const w = width * (0.65 + rand() * 0.55 + Math.max(0, ny) * 0.45);
    return [x + nx * w, y + ny * w] as const;
  });
}
