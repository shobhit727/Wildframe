/**
 * The cast: figures drawn in code, one per title, moving at twelve drawings a
 * second. A figure faces right and stands with its feet on y = 0, about 200
 * units tall. Colours are named by role so a figure can be shown painted,
 * inked, or as a rough.
 */
import { bend, blob, hash, limb, path, polygon, random, swell, type Pt } from './draw';

/** Drawings in one loop; at twelve a second a loop lasts a second. */
export const DRAWINGS = 12;

export type Paint = 'ink' | 'skin' | 'cloth' | 'accent' | 'white' | 'red';
export interface Mark {
  d: string;
  paint: Paint;
}

export type Action = 'walk' | 'run' | 'slouch' | 'dance' | 'prowl' | 'flap';

export interface Figure {
  seed: number;
  action: Action;
  build: { w: number; h: number; pear: number; power: number; leg: number };
  eye: { r: number; lid: number; gap: number; count: number };
  mouth: 'flat' | 'teeth' | 'yell' | 'tongue';
  top: 'bald' | 'tuft' | 'horns' | 'spikes' | 'cap' | 'ears' | 'hairs';
  belly: 'plain' | 'shirt' | 'spots' | 'tie';
}

const pick = <T,>(rand: () => number, from: readonly T[]): T => from[Math.floor(rand() * from.length)];

const BUILDS = [
  { w: 46, h: 60, pear: 0.24, power: 2.3, leg: 56 },
  { w: 33, h: 78, pear: 0.08, power: 2.6, leg: 46 },
  { w: 66, h: 50, pear: 0.14, power: 2.4, leg: 40 },
  { w: 50, h: 56, pear: -0.22, power: 2.5, leg: 58 },
  { w: 47, h: 64, pear: 0, power: 4.4, leg: 48 },
] as const;

/**
 * Makes the figure for a key (usually a title id). The same key always gives the same
 * figure: build, eyes, mouth, head and belly are chosen from a seeded random number generator.
 * An action can be given to override the random one.
 */
export function castFigure(key: string, action?: Action): Figure {
  const seed = hash(key);
  const rand = random(seed);
  rand();
  return {
    seed,
    action: action ?? pick(rand, ['walk', 'run', 'slouch', 'dance', 'prowl', 'flap', 'walk', 'dance'] as const),
    build: pick(rand, BUILDS),
    eye: { r: 14 + rand() * 9, lid: 0.15 + rand() * 0.5, gap: 0.86 + rand() * 0.2, count: pick(rand, [2, 2, 2, 2, 1, 3]) },
    mouth: pick(rand, ['flat', 'teeth', 'yell', 'tongue'] as const),
    top: pick(rand, ['bald', 'tuft', 'horns', 'spikes', 'cap', 'ears', 'hairs'] as const),
    belly: pick(rand, ['plain', 'shirt', 'spots', 'tie', 'shirt'] as const),
  };
}

const TAU = Math.PI * 2;

/** How tall the figure stands, headgear included. */
export function heightOf(f: Figure): number {
  const extra = { bald: 4, tuft: 32, horns: 30, spikes: 26, cap: 14, ears: 44, hairs: 22 }[f.top];
  if (f.action === 'prowl') return 156;
  if (f.action === 'flap') return 186 + extra;
  return f.build.leg + f.build.h * 1.86 + extra + (f.action === 'dance' ? 12 : 4);
}

const traced = new WeakMap<Figure, Mark[][]>();

/** One drawing of the figure, back to front. Traced once, then kept with the figure. */
export function drawing(f: Figure, index: number): Mark[] {
  const i = ((index % DRAWINGS) + DRAWINGS) % DRAWINGS;
  let kept = traced.get(f);
  if (!kept) traced.set(f, (kept = []));
  return (kept[i] ??= trace(f, i));
}

/**
 * Builds one frame of the figure as a list of SVG path marks, drawn one after another
 * (later marks lie on top). Small helper functions inside it draw the eyes and the other parts.
 * Each mark has a paint name that decides its colour.
 */
function trace(f: Figure, i: number): Mark[] {
  const t = i / DRAWINGS;
  // Three alternating tracings keep the line alive without making it shake.
  const line = random(f.seed + (i % 3) * 7919);
  const marks: Mark[] = [];
  const put = (ring: Pt[], paint: Paint, w = 3.6) => {
    marks.push({ d: path(swell(ring, w, line)), paint: 'ink' });
    if (paint !== 'ink') marks.push({ d: path(ring), paint });
  };
  const flat = (ring: Pt[], paint: Paint, sharp = false) => marks.push({ d: sharp ? polygon(ring) : path(ring), paint });

  const face = (cx: number, cy: number, scale: number, blink: boolean, look: Pt = [0.34, 0.1]) => {
    const { count, gap } = f.eye;
    const r = f.eye.r * scale * (count === 1 ? 1.35 : count === 3 ? 0.78 : 1);
    const lid = blink ? 1 : f.eye.lid;
    for (let e = 0; e < count; e++) {
      const x = cx + (e - (count - 1) / 2) * r * 2 * gap;
      const y = cy + (e % 2) * r * 0.12;
      const er = r * (e === 0 && count > 1 ? 0.92 : 1);
      put(blob(x, y, er, er * 1.06, { n: 12 }), 'white', 2.8);
      if (!blink) flat(blob(x + er * look[0], y + er * (look[1] + lid * 0.42), er * 0.24, er * 0.28, { n: 8 }), 'ink');
      // The lid is the top slice of the eye in skin, closed by a heavy line.
      const cut = -1 + lid * 2;
      const arc: Pt[] = Array.from({ length: 9 }, (_, k) => {
        const a = Math.PI + Math.asin(Math.max(-1, Math.min(1, -cut))) + (k / 8) * (Math.PI - 2 * Math.asin(Math.max(-1, Math.min(1, -cut))));
        return [x + Math.cos(a) * er * 1.02, y + Math.sin(a) * er * 1.08] as const;
      });
      if (lid > 0.06) {
        flat(arc, 'skin');
        const l = arc[0];
        const rr = arc[arc.length - 1];
        flat(limb(bend([l[0] - 1, l[1]], [x, l[1] + er * 0.12], [rr[0] + 1, rr[1]], 5), [2.4, 2.8, 2.2]), 'ink');
      }
    }
  };

  const mouth = (cx: number, cy: number, w: number, open: number) => {
    if (f.mouth === 'flat') {
      flat(limb(bend([cx - w, cy + 2], [cx + w * 0.2, cy - 5], [cx + w, cy + 4], 6), [2, 2.8, 2]), 'ink');
      flat(limb(bend([cx + w * 0.1, cy + 9], [cx + w * 0.35, cy + 11], [cx + w * 0.6, cy + 9], 4), [1.6]), 'ink');
      return;
    }
    if (f.mouth === 'teeth') {
      const h = 7 + open * 3;
      put(blob(cx, cy, w, h, { power: 3.6, n: 14 }), 'white', 3);
      flat(limb([[cx - w * 0.92, cy], [cx, cy + 1], [cx + w * 0.92, cy - 0.5]], [1.3]), 'ink');
      for (let k = 1; k < 5; k++) {
        const x = cx - w + (k / 5) * w * 2 + (k % 2);
        flat(limb([[x, cy - h * 0.86], [x + 0.6, cy], [x, cy + h * 0.86]], [1.1]), 'ink');
      }
      return;
    }
    const h = f.mouth === 'yell' ? 11 + open * 9 : 8 + open * 3;
    flat(swell(blob(cx, cy, w * 0.86, h, { pear: -0.12, n: 14 }), 3, line), 'ink');
    flat(blob(cx + 2, cy + h * 0.52, w * 0.52, h * 0.42, { n: 10 }), 'red');
    flat([[cx - w * 0.5, cy - h * 0.86], [cx + w * 0.52, cy - h * 0.88], [cx + w * 0.42, cy - h * 0.42], [cx - w * 0.4, cy - h * 0.4]], 'white', true);
    if (f.mouth === 'tongue') put(limb([[cx + 4, cy + h * 0.4], [cx + 9, cy + h + 7], [cx + 8 + open * 4, cy + h + 16]], [6, 7, 6]), 'red', 2.4);
  };

  const headgear = (cx: number, top: number, w: number, sway: number) => {
    switch (f.top) {
      case 'tuft':
        put([[cx - 15, top + 9], [cx - 21 + sway, top - 15], [cx - 7, top - 5], [cx + sway, top - 28], [cx + 5, top - 7], [cx + 20 + sway, top - 18], [cx + 16, top + 8]], 'accent', 3);
        break;
      case 'horns':
        for (const s of [-1, 1]) put(limb([[cx + s * w * 0.55, top + 12], [cx + s * w * 0.86, top - 8], [cx + s * w * 0.62, top - 27]], [8, 5.5, 1]), 'white', 3);
        break;
      case 'spikes':
        for (let k = -2; k <= 2; k++) put(limb([[cx + k * w * 0.27, top + 9 + Math.abs(k) * 4], [cx + k * w * 0.36 + sway * 0.6, top - 20 + Math.abs(k) * 6]], [7, 1]), 'accent', 2.8);
        break;
      case 'cap':
        put(blob(cx - 3, top + 7, w * 0.78, 17, { power: 2.8, n: 14 }), 'accent', 3.2);
        put(limb([[cx + w * 0.3, top + 16], [cx + w * 0.8, top + 15], [cx + w * 1.28, top + 20]], [5, 5, 3.5]), 'accent', 3.2);
        break;
      case 'ears':
        for (const s of [-1, 1]) put(limb([[cx + s * w * 0.5, top + 14], [cx + s * w * 0.72 + sway, top - 14], [cx + s * w * 0.6 + sway * 1.8, top - 38]], [9, 9, 5]), 'skin', 3.2);
        break;
      case 'hairs':
        for (let k = -1; k <= 1; k++) flat(limb(bend([cx + k * 7, top + 6], [cx + k * 13, top - 13], [cx + k * 20 + sway + 5, top - 17], 5), [2, 1.6, 1.1]), 'ink');
        break;
    }
  };

  if (f.action === 'prowl') prowl();
  else if (f.action === 'flap') flap();
  else upright();
  return marks;

  /** Two legs, two arms, a face on a body. */
  function upright() {
    const { w, h, pear, power, leg } = f.build;
    const run = f.action === 'run';
    const dance = f.action === 'dance';
    const still = f.action === 'slouch';
    const stride = run ? 44 : 27;
    const bob = still ? Math.sin(t * TAU) * 1.6 : dance ? Math.abs(Math.sin(t * TAU)) * -15 + 7 : Math.cos(t * TAU * 2) * (run ? 7 : 4);
    const squash = 1 + (still ? Math.sin(t * TAU) * 0.018 : dance ? Math.cos(t * TAU * 2) * 0.06 : Math.cos(t * TAU * 2) * 0.03);
    const lean = run ? 0.2 : still ? 0.05 : dance ? Math.sin(t * TAU) * 0.13 : 0.06;
    const hipY = -leg + bob;
    const cy = hipY - h * 0.84;
    const cx = Math.sin(lean) * h * 0.4;
    const bw = w * squash;
    const bh = h / squash;
    const at = (x: number, y: number): Pt => [cx + x * Math.cos(lean) - y * Math.sin(lean), cy + x * Math.sin(lean) + y * Math.cos(lean)];

    const legs = (side: 0 | 1) => {
      const p = (t + side * 0.5) % 1;
      const hip: Pt = [(side ? -1 : 1) * w * 0.32, hipY - 6];
      let foot: Pt;
      let toe = 0;
      if (still) foot = [hip[0] + (side ? -5 : 7), 0];
      else if (dance) foot = [hip[0] * 1.9 + (side ? -4 : 4), Math.min(0, Math.sin((t + side * 0.5) * TAU) * -16)];
      else if (p < 0.5) foot = [stride - p * 4 * stride, 0];
      else {
        const u = (p - 0.5) * 2;
        foot = [-stride + u * 2 * stride, -Math.sin(u * Math.PI) * (run ? 34 : 17)];
        toe = Math.sin(u * TAU) * (run ? 0.75 : 0.45);
      }
      const knee: Pt = [(hip[0] + foot[0]) / 2 + (still ? 1 : dance ? (side ? -15 : 15) : 15), (hip[1] + foot[1]) / 2 - (run ? 5 : 0)];
      put(limb(bend(hip, knee, [foot[0], foot[1] - 9], 6), [6.5, 6, 5.4]), 'skin', 3);
      put(blob(foot[0] + 8, foot[1] - 7, 17, 8, { tilt: toe, power: 2.5, n: 12 }), 'accent', 3.2);
    };

    const arms = (side: 0 | 1) => {
      const s = side ? -1 : 1;
      const from = at(s * bw * (0.86 + pear * 0.1), bh * (still || dance ? 0.12 : 0.34));
      const swing = Math.sin((t + (side ? 0.5 : 0)) * TAU);
      let hand: Pt;
      let via: Pt;
      if (still) {
        hand = [from[0] + s * 7, from[1] + 47];
        via = [from[0] + s * 15, from[1] + 22];
      } else if (dance) {
        hand = [from[0] + s * 30, from[1] - 42 + swing * 22];
        via = [from[0] + s * 34, from[1] + 5];
      } else {
        hand = [from[0] + swing * (run ? 46 : 27), from[1] + (run ? 10 : 30) - Math.abs(swing) * 7];
        via = [from[0] - 13 + swing * 6, from[1] + 25];
      }
      put(limb(bend(from, via, hand, 6), [5.6, 5.2, 5]), 'skin', 3);
      put(blob(hand[0], hand[1], 9.5, 8.5, { n: 10 }), 'skin', 3);
    };

    if (!still && !dance) arms(1);
    legs(1);
    legs(0);

    const tilted = (ring: Pt[]): Pt[] => ring.map(([x, y]) => at(x, y));
    const sway = Math.sin(t * TAU * 2) * 4;
    const crown = at(0, -bh);
    if (f.top === 'ears' || f.top === 'horns' || f.top === 'spikes') headgear(crown[0], crown[1], bw * (1 - pear * 0.8), sway);
    const body = blob(0, 0, bw, bh, { pear, power, n: 20 });
    put(tilted(body), 'skin', 4.4);
    if (f.belly === 'shirt' || f.belly === 'tie') {
      // The lower part of the body ring, cut at the collar.
      const cut = bh * 0.3;
      const low = body.filter(([, y]) => y > cut);
      const edge = (s: 1 | -1) => Math.max(...body.filter(([x, y]) => x * s > 0 && y > cut * 0.4).map(([x]) => Math.abs(x))) * s;
      const sorted = [...low].sort((a, b) => Math.atan2(a[1], a[0]) - Math.atan2(b[1], b[0]));
      flat(tilted([[edge(1) * 0.985, cut], ...sorted.map(([x, y]) => [x * 0.99, y * 0.99] as const), [edge(-1) * 0.985, cut], [0, cut + 5]]), 'cloth');
      if (f.belly === 'tie') put(tilted([[-5, cut + 3], [6, cut + 3], [4, cut + 13], [9, cut + 31], [1, cut + 39], [-7, cut + 30], [-3, cut + 13]]), 'accent', 2.2);
    }
    if (f.belly === 'spots') {
      const spot = random(f.seed + 5);
      for (let k = 0; k < 6; k++) {
        const a = spot() * TAU;
        flat(tilted(blob(Math.cos(a) * bw * 0.68, bh * 0.44 + Math.sin(a) * bh * 0.32, 4 + spot() * 6, 4 + spot() * 4, { n: 9 })), 'cloth');
      }
    }
    if (f.top !== 'ears' && f.top !== 'horns' && f.top !== 'spikes') headgear(crown[0], crown[1], bw * (1 - pear * 0.8), sway);

    const eyes = at(bw * 0.2, -bh * 0.42);
    face(eyes[0], eyes[1], Math.min(1, bw / 44), i === 7, run ? [0.5, 0] : undefined);
    const lips = at(bw * 0.24, bh * 0.06);
    mouth(lips[0], lips[1], bw * 0.44, (Math.sin(t * TAU * 2) + 1) / 2);
    if (still || dance) arms(1);
    arms(0);
  }

  /** Four legs, low back, nose to the ground. */
  function prowl() {
    const leg = 50;
    const bob = Math.cos(t * TAU * 2) * 3;
    const foot = (x: number, phase: number, near: boolean) => {
      const p = (t + phase) % 1;
      const reach = 22;
      const u = (p - 0.5) * 2;
      const fx = x + (p < 0.5 ? reach - p * 4 * reach : -reach + u * 2 * reach);
      const fy = p < 0.5 ? 0 : -Math.sin(u * Math.PI) * 13;
      put(limb(bend([x, -leg + bob], [(x + fx) / 2 - 9, (fy - leg) / 2], [fx, fy - 7], 6), [near ? 11 : 10, 7, 6]), near ? 'skin' : 'cloth', 3.2);
      put(blob(fx + 5, fy - 5, 11, 6, { n: 10 }), near ? 'skin' : 'cloth', 3);
    };
    const wag = Math.sin(t * TAU * 2);
    foot(-44, 0.5, false);
    foot(44, 0, false);
    put(limb(bend([-62, -74 + bob], [-96, -88 - wag * 8], [-102 + wag * 9, -124], 6), [7, 5, 3]), 'skin', 3.2);
    put(limb([[-60, -66 + bob], [-22, -74 + bob * 0.4], [18, -68 - bob * 0.4], [54, -76 + bob]], [23, 25, 26, 25]), 'skin', 4.4);
    if (f.belly !== 'plain') for (let k = 0; k < 4; k++) flat(limb([[-52 + k * 25, -93 + (k % 2) * 3], [-49 + k * 25, -78]], [5.5, 2]), 'cloth');
    foot(-50, 0, true);
    foot(38, 0.5, true);
    const hx = 78;
    const hy = -104 + bob * 1.6;
    for (const s of [-1, 1]) put(limb([[hx - 8 + s * 15, hy - 20], [hx - 12 + s * 23, hy - 43 + wag * 2]], [10, 3]), 'skin', 3.2);
    put(blob(hx, hy, 33, 28, { power: 2.4, n: 16 }), 'skin', 4.2);
    put(blob(hx + 27, hy + 12, 23, 15, { power: 2.6, n: 14 }), 'skin', 3.4);
    flat(blob(hx + 46, hy + 3, 7, 5.5, { n: 9 }), 'ink');
    face(hx + 6, hy - 9, 0.72, i === 7);
    mouth(hx + 27, hy + 17, 16, (wag + 1) / 2);
  }

  /** A stout bird that would rather be walking. */
  function flap() {
    const beat = Math.sin(t * TAU * 2);
    const y = -112 - beat * 9;
    const wing = (near: boolean) => {
      const root: Pt = [near ? -2 : 12, y - 4];
      const elbow: Pt = [root[0] - 24, root[1] - 8 - beat * 26];
      const tip: Pt = [root[0] - (near ? 58 : 44), root[1] + 6 - beat * 58];
      put(limb(bend(root, elbow, tip, 6), [15, 19, 20, 17, 12, 7]), near ? 'cloth' : 'accent', 3.6);
    };
    wing(false);
    for (const s of [0, 1]) flat(limb(bend([-8 + s * 16, y + 38], [-13 + s * 16, y + 58], [-24 + s * 16 - beat * 4, y + 66], 5), [2.6]), 'ink');
    put([[-40, y + 6], [-76, y - 6 + beat * 5], [-82, y + 9 + beat * 5], [-72, y + 23 + beat * 3], [-38, y + 24]], 'accent', 3.4);
    put(blob(0, y, 48, 42, { tilt: -0.14, pear: 0.1, power: 2.2, n: 20 }), 'skin', 4.4);
    put(blob(38, y - 34, 27, 26, { n: 16 }), 'skin', 4);
    flat(blob(26, y - 14, 25, 19, { n: 14 }), 'skin');
    headgear(36, y - 59, 26, beat * 4);
    const gape = f.mouth === 'yell' ? 9 + beat * 5 : 3;
    put([[58, y - 40], [90, y - 28 - gape * 0.4], [60, y - 25]], 'accent', 3);
    put([[57, y - 27], [80, y - 20 + gape * 0.6], [55, y - 15]], 'accent', 3);
    face(41, y - 41, 0.74, i === 7);
    wing(true);
  }
}
