/**
 * Colour contracts for the dark violet UI, both enforced here.
 *
 * 1. THE LILAC FILL CARRIES DARK INK.
 *
 * `bg-brand` (lilac) is a fill. White on it is about 2:1, so a button on that
 * fill takes `text-ink` and never `text-white`. Lilac as TEXT is
 * `text-brand-400`. Red is reserved for danger and failure: `red-400` is the
 * legible red for danger text; `red-500` and darker reds fail AA as text on
 * the dark surfaces. White labels sit on the flat house inks (violet, cobalt)
 * and on `red-600`.
 *
 * 2. SECONDARY TEXT USES THE MUTED RAMP, NOT THE DARK STOCK GREYS.
 *
 * On the `night`, `dark.900` and `dark.800` surfaces, `zinc-500`/`gray-500`
 * and the 600/700 steps fall under 4.5:1. Use `text-muted` and
 * `text-muted-subtle`, or `text-zinc-400` and lighter.
 *
 * Part (a) scans the source tree for the banned spellings; part (b) reads the
 * real tokens from tailwind.config.ts, globals.css and components/cast/inks.ts
 * and re-checks the ratios, so neither rule can be met by a palette that fails.
 * Nothing in part (b) is a copy of a palette value, except the pairs'
 * structure: which token sits on which surface.
 */
import { readFileSync, readdirSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

import { INK, INK_SETS } from '@/components/cast/inks';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const WEB_ROOT = path.resolve(HERE, '..', '..');
const REPO_ROOT = path.resolve(WEB_ROOT, '..', '..');
const SRC_ROOT = path.join(WEB_ROOT, 'src');
const TAILWIND_CONFIG = path.join(WEB_ROOT, 'tailwind.config.ts');
const GLOBALS_CSS = path.join(SRC_ROOT, 'app', 'globals.css');
const HERO_BANNER = path.join(SRC_ROOT, 'components', 'browse', 'HeroBanner.tsx');

/** WCAG 2.1 AA minimum contrast for normal-size text. */
const AA_TEXT_MIN = 4.5;


const SOURCE_EXTENSIONS = new Set(['.ts', '.tsx', '.css']);

/**
 * Text-colour utilities that fail AA on the dark surfaces.
 *
 * `red-500` (#ee5d4a) is 3.9:1 on a raised panel and the darker reds are
 * lower; red text must be `text-red-400`. `gray-500`/`zinc-500` (#7f9a8e) are
 * 4.3:1 on a panel and 3.4:1 on a field, and the 600/700 steps are darker
 * still. Use `text-muted` and `text-muted-subtle` instead. Only the TEXT
 * utilities are banned: `bg-zinc-600` and `bg-red-600` are fills that carry
 * white labels and stay legal.
 *
 * The match is anchored to a whole class token, so a variant prefix
 * (`hover:text-red-500`) still matches, a `/opacity` suffix still matches, and
 * a fill, a different token or a URL that merely contains the string does not.
 */
const BANNED_TEXT_CLASSES = [
  /^\.?(?:[!]?[^\s'"`:]*:)*[!]?text-(?:red-500|red-600|red-700)(?![A-Za-z0-9_-])/,
  /^\.?(?:[!]?[^\s'"`:]*:)*[!]?text-(?:gray-500|gray-600|gray-700|zinc-500|zinc-600|zinc-700)(?![A-Za-z0-9_-])/,
];

/** The amber fill (`bg-brand`, `bg-brand-500`, ...) without an opacity tint. */
const AMBER_FILL = /^\.?(?:[!]?[^\s'"`:]*:)*[!]?bg-brand(?:-(?:300|400|500|600))?(?![A-Za-z0-9_/-])/;
/** White text, with or without a variant prefix. */
const WHITE_TEXT = /^\.?(?:[!]?[^\s'"`:]*:)*[!]?text-white(?![A-Za-z0-9_-])/;
/** A quoted string literal: the unit a class list is written in. */
const STRING_LITERAL = /(["'`])((?:\\[\s\S]|(?!\1)[^\\])*)\1/g;

/** A class is a whitespace- and quote-delimited token in the source. */
const CLASS_TOKEN = /[^\s'"`]+/g;

interface Violation {
  file: string;
  line: number;
  offender: string;
}

function sourceFiles(dir: string): string[] {
  const found: string[] = [];
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      // Test files are not shipped to the browser and routinely quote the
      // banned spellings (including this file's own table above), so they are
      // outside the contract.
      if (entry.name === '__tests__') continue;
      found.push(...sourceFiles(full));
    } else if (SOURCE_EXTENSIONS.has(path.extname(entry.name))) {
      found.push(full);
    }
  }
  return found.sort();
}

/**
 * Blank out comments while preserving every newline, so a match still reports
 * the line it was written on. A comment that documents the rule must not read
 * as a violation of it.
 */
function stripComments(source: string): string {
  return source
    .replace(/\/\*[\s\S]*?\*\//g, (block) => block.replace(/[^\n]/g, ' '))
    .replace(/(^|\s)\/\/[^\n]*/gm, (line, lead: string) =>
      lead + ' '.repeat(line.length - lead.length),
    );
}

function lineOf(source: string, index: number): number {
  return source.slice(0, index).split('\n').length;
}

/** Class strings that put `text-white` and an amber fill together. */
function whiteOnAmber(text: string): string[] {
  const found: string[] = [];
  for (const literal of text.matchAll(STRING_LITERAL)) {
    const tokens = literal[2].match(CLASS_TOKEN) ?? [];
    if (tokens.some((t) => AMBER_FILL.test(t)) && tokens.some((t) => WHITE_TEXT.test(t))) {
      found.push(literal[2].trim());
    }
  }
  return found;
}

function findWhiteOnAmber(): Violation[] {
  const violations: Violation[] = [];
  for (const file of sourceFiles(SRC_ROOT)) {
    const source = stripComments(readFileSync(file, 'utf8'));
    for (const match of source.matchAll(STRING_LITERAL)) {
      const [offender] = whiteOnAmber(match[0]);
      if (offender === undefined) continue;
      violations.push({
        file: path.relative(REPO_ROOT, file),
        line: lineOf(source, match.index),
        offender,
      });
    }
  }
  return violations;
}

function findViolations(): Violation[] {
  const violations: Violation[] = [];
  for (const file of sourceFiles(SRC_ROOT)) {
    const source = stripComments(readFileSync(file, 'utf8'));
    for (const match of source.matchAll(CLASS_TOKEN)) {
      if (!BANNED_TEXT_CLASSES.some((pattern) => pattern.test(match[0]))) continue;
      violations.push({
        file: path.relative(REPO_ROOT, file),
        line: lineOf(source, match.index),
        offender: match[0],
      });
    }
  }
  return violations;
}

/** The banned class tokens present in a piece of text, for the scanner's own tests. */
function bannedTokens(text: string): string[] {
  const found: string[] = [];
  for (const match of text.matchAll(CLASS_TOKEN)) {
    if (BANNED_TEXT_CLASSES.some((pattern) => pattern.test(match[0]))) {
      found.push(match[0]);
    }
  }
  return found;
}

/**
 * Parse one colour scale out of the Tailwind config as text.
 *
 * The config cannot be imported: it calls `require('@tailwindcss/typography')`
 * at module scope, which throws in the ESM test environment, and importing it
 * would also drag a file outside `tsconfig.json`'s `include` into the program
 * with a `require` that has no type.
 */
const scales = new Map<string, Record<string, string>>();

function tailwindColorScale(name: string): Record<string, string> {
  const cached = scales.get(name);
  if (cached) return cached;

  const config = readFileSync(TAILWIND_CONFIG, 'utf8');
  const block = new RegExp(`\\b${name}\\s*:\\s*\\{([^}]*)\\}`).exec(config);
  if (!block) {
    throw new Error(`no "${name}" colour block found in ${TAILWIND_CONFIG}`);
  }
  const scale: Record<string, string> = {};
  for (const match of block[1].matchAll(/([A-Za-z0-9]+)\s*:\s*["'](#[0-9a-fA-F]{3,8})["']/g)) {
    scale[match[1]] = match[2];
  }
  scales.set(name, scale);
  return scale;
}

/** A single-value colour such as `night: "#122822"` at the top of `colors`. */
function tailwindTopLevelColor(name: string): string {
  const config = readFileSync(TAILWIND_CONFIG, 'utf8');
  const match = new RegExp(`^\\s*${name}\\s*:\\s*["'](#[0-9a-fA-F]{6})["']`, 'm').exec(config);
  if (!match) throw new Error(`no top-level "${name}" colour found in ${TAILWIND_CONFIG}`);
  return match[1];
}

function linearize(channel: number): number {
  const c = channel / 255;
  return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
}

function relativeLuminance(hex: string): number {
  const raw = hex.replace('#', '').trim();
  const full =
    raw.length === 3
      ? raw
          .split('')
          .map((c) => c + c)
          .join('')
      : raw;
  if (!/^[0-9a-fA-F]{6}$/.test(full)) {
    throw new Error(`unsupported hex colour: ${hex}`);
  }
  const [r, g, b] = [0, 2, 4].map((i) => parseInt(full.slice(i, i + 2), 16));
  return 0.2126 * linearize(r) + 0.7152 * linearize(g) + 0.0722 * linearize(b);
}

function contrastRatio(a: string, b: string): number {
  const la = relativeLuminance(a);
  const lb = relativeLuminance(b);
  return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05);
}

/** Surfaces text sits on, read from the real palette. */
const PAGE_BACKGROUND = tailwindTopLevelColor('night');
const RAISED_CARD = tailwindColorScale('dark')['900'];
const RAISED_INPUT = tailwindColorScale('dark')['800'];
const SURFACES: Array<[string, string]> = [
  ['the page background', PAGE_BACKGROUND],
  ['a raised card', RAISED_CARD],
  ['a form field', RAISED_INPUT],
];

describe('colour accessibility contract', () => {
  describe('rule enforcement', () => {
    it('never uses a red or stock grey that fails AA as a text colour', () => {
      const violations = findViolations();

      const detail = violations
        .map((v) => `  ${v.file}:${v.line} — ${v.offender}`)
        .join('\n');

      expect(
        violations,
        [
          'These text colours fail WCAG 2.1 AA (4.5:1) on the dark surfaces.',
          'Use `text-red-400` for danger text, `text-muted` / `text-muted-subtle`',
          'for secondary text, and `text-brand-400` for amber text.',
          detail,
        ].join('\n'),
      ).toEqual([]);
    });

    it('never puts white text on the amber fill', () => {
      const violations = findWhiteOnAmber();

      const detail = violations
        .map((v) => `  ${v.file}:${v.line} — ${v.offender}`)
        .join('\n');

      expect(
        violations,
        [
          'White on amber (`bg-brand`) is 1.65:1. Amber fills carry `text-ink`',
          '(9.5:1) and never `text-white`.',
          detail,
        ].join('\n'),
      ).toEqual([]);
    });

    it('no longer uses the retired red brand colour anywhere', () => {
      const offenders: string[] = [];
      for (const file of sourceFiles(SRC_ROOT)) {
        const source = stripComments(readFileSync(file, 'utf8'));
        const hit = /#e50914/i.exec(source);
        if (hit) offenders.push(`${path.relative(REPO_ROOT, file)}:${lineOf(source, hit.index)}`);
      }
      expect(offenders, 'the old red brand #e50914 is retired; red means danger only').toEqual([]);
    });

    it('accepts the legal fills, tints and text colours', () => {
      // Guards the scanner itself: a rule that flags a legal form blocks the
      // team and gets the rule deleted.
      const legal = [
        'bg-brand',
        'bg-brand text-ink',
        'hover:bg-brand-600',
        'border-brand',
        'text-white',
        'text-brand-400',
        'text-brand-300',
        'hover:text-brand-300',
        'text-red-400',
        'bg-red-600 text-white',
        'bg-red-500/15',
        'text-mint',
        'text-coral',
        'text-muted',
        'text-muted-subtle',
        'hover:text-muted',
        'bg-zinc-600',
        'ring-zinc-500/25',
        'bg-zinc-500/15',
        'border-gray-500',
        'text-gray-400',
        'text-zinc-400',
        'text-gray-300',
      ];

      expect(
        bannedTokens(legal.join(' ')),
        `the scanner flagged a legal form: ${legal.join(', ')}`,
      ).toEqual([]);
      for (const classes of legal) expect(whiteOnAmber(`"${classes}"`), classes).toEqual([]);
      // A tinted amber surface and a separate white label are not a pairing.
      expect(whiteOnAmber('"bg-brand/10 text-white"')).toEqual([]);
    });

    it('still catches the banned text colours', () => {
      // A scanner that matches nothing is not a contract.
      expect(bannedTokens('text-red-500')).toEqual(['text-red-500']);
      expect(bannedTokens('hover:text-red-600')).toEqual(['hover:text-red-600']);
      expect(bannedTokens('text-red-500/80')).toEqual(['text-red-500/80']);
      expect(bannedTokens('text-red-700')).toEqual(['text-red-700']);
      expect(bannedTokens('text-gray-500')).toEqual(['text-gray-500']);
      expect(bannedTokens('text-gray-600')).toEqual(['text-gray-600']);
      expect(bannedTokens('text-gray-700')).toEqual(['text-gray-700']);
      expect(bannedTokens('hover:text-zinc-500')).toEqual(['hover:text-zinc-500']);
      expect(bannedTokens('text-zinc-600')).toEqual(['text-zinc-600']);
      expect(bannedTokens('text-zinc-700')).toEqual(['text-zinc-700']);
    });

    it('still catches white text on the amber fill', () => {
      expect(whiteOnAmber('className="bg-brand text-white px-4"')).toEqual(['bg-brand text-white px-4']);
      expect(whiteOnAmber("'px-4 text-white bg-brand-500'")).toHaveLength(1);
      expect(whiteOnAmber('`hover:bg-brand-600 font-bold hover:text-white`')).toHaveLength(1);
      expect(whiteOnAmber("'bg-brand text-ink' + ' text-white'")).toEqual([]);
    });

    it('does not read a URL or a comment as a violation', () => {
      expect(bannedTokens("'https://example.test/text-red-500'")).toEqual([]);
      expect(bannedTokens(stripComments('// use text-red-500 for the brand'))).toEqual([]);
      expect(whiteOnAmber(stripComments('// bg-brand text-white'))).toEqual([]);
    });
  });

  describe('value enforcement', () => {
    const expectAA = (fg: string, bg: string, what: string, min = AA_TEXT_MIN) => {
      const ratio = contrastRatio(fg, bg);
      expect(
        ratio,
        `${what}: ${fg} on ${bg} is ${ratio.toFixed(2)}:1, under the ${min}:1 minimum`,
      ).toBeGreaterThanOrEqual(min);
    };

    it('reads real surfaces, not placeholders', () => {
      for (const [, hex] of SURFACES) expect(hex).toMatch(/^#[0-9a-f]{6}$/i);
      expect(
        readFileSync(GLOBALS_CSS, 'utf8').toLowerCase(),
        'the page background in src/app/globals.css no longer matches the `night` token',
      ).toContain(PAGE_BACKGROUND.toLowerCase());
    });

    it.each(SURFACES)('keeps white text legible on %s', (name, surface) => {
      expectAA(tailwindColorScale('dark')['50'] ?? '#ffffff', surface, `white on ${name}`);
    });

    it.each(SURFACES)('keeps brand.400 legible as lilac text on %s', (name, surface) => {
      expectAA(tailwindColorScale('brand')['400'], surface, `brand.400 on ${name}`);
    });

    it.each(SURFACES)('keeps red-400 legible as danger text on %s', (name, surface) => {
      expectAA(tailwindColorScale('red')['400'], surface, `red.400 on ${name}`);
    });

    it('keeps dark ink legible on every lilac fill', () => {
      const ink = tailwindTopLevelColor('ink');
      const brand = tailwindColorScale('brand');
      for (const step of ['DEFAULT', '500', '600']) {
        expect(brand[step], `brand.${step} is missing`).toBeTruthy();
        expectAA(ink, brand[step], `ink on brand.${step}`);
      }
    });

    it('rules out white text on the lilac fill by value, not only by the scan', () => {
      expect(
        contrastRatio('#ffffff', tailwindColorScale('brand')['DEFAULT']),
        'if white ever clears AA on the fill, the white-on-lilac ban can be revisited; until then it is load-bearing',
      ).toBeLessThan(AA_TEXT_MIN);
    });

    it.each([
      ['violet', () => tailwindTopLevelColor('violet')],
      ['cobalt', () => tailwindTopLevelColor('cobalt')],
      ['red-600', () => tailwindColorScale('red')['600']],
    ])('keeps white text legible on %s', (name, fill) => {
      expectAA('#ffffff', fill(), `white on ${name}`);
    });

    it('keeps the text colour and the fill colour as different values', () => {
      const brand = tailwindColorScale('brand');
      expect(
        brand['400'].toLowerCase(),
        'brand.400 and brand.500 must differ: lilac text and the lilac fill are separate steps',
      ).not.toBe(brand['500'].toLowerCase());
    });

    it('keeps the house inks in the palette identical to the cast inks', () => {
      const cast = new Set(INK_SETS.map((i) => i.ground.toLowerCase()));
      expect(cast.has(tailwindTopLevelColor('cobalt').toLowerCase())).toBe(true);
      expect(cast.has(tailwindTopLevelColor('violet').toLowerCase())).toBe(true);
    });

    it('keeps the focus ring visible: white outline against its ink band, 3:1', () => {
      const css = readFileSync(GLOBALS_CSS, 'utf8');
      const rule = /:focus-visible\s*\{([^}]*)\}/.exec(css);
      expect(rule, ':focus-visible rule missing from globals.css').toBeTruthy();
      const outline = /outline:\s*[^;#]*(#[0-9a-fA-F]{6})/.exec(rule![1]);
      const band = /box-shadow:[^;]*(#[0-9a-fA-F]{6})/.exec(rule![1]);
      expect(outline, 'the focus outline needs a hex colour').toBeTruthy();
      expect(band, 'the focus ring needs an ink band (box-shadow) around the outline').toBeTruthy();
      expectAA(outline![1], band![1], 'focus outline against its band', 3);
      expect(band![1].toLowerCase(), 'the ring band is the ink').toBe(INK.toLowerCase());
    });

    it.each(['violet', 'cobalt'])('keeps the hero secondary button legible on %s', (name) => {
      const hero = readFileSync(HERO_BANNER, 'utf8');
      const tint = /'wf-btn bg-ink\/(\d+) text-white/.exec(hero);
      expect(tint, 'the dark-ground hero secondary button (bg-ink/NN text-white) was not found').toBeTruthy();
      const alpha = Number(tint![1]) / 100;
      const ground = tailwindTopLevelColor(name);
      const mix = (g: string, i: string) => {
        const ch = (h: string, k: number) => parseInt(h.slice(1 + k * 2, 3 + k * 2), 16);
        return '#' + [0, 1, 2].map((k) => Math.round(ch(g, k) * (1 - alpha) + ch(i, k) * alpha).toString(16).padStart(2, '0')).join('');
      };
      expectAA('#ffffff', mix(ground, tailwindTopLevelColor('ink')), `hero secondary button on ${name}`);
    });

    describe('house ink sets (type on ground)', () => {
      it.each(INK_SETS.map((inks, i) => [i, inks.ground, inks.type] as const))(
        'set %i: type on ground %s reads',
        (_i, ground, type) => {
          // Lettering is large text (3:1 would do); the sets all clear the
          // body-text bar, so that stricter bar is enforced.
          expectAA(type, ground, 'house ink lettering', AA_TEXT_MIN);
        },
      );
    });
  });

  describe('muted text palette', () => {
    it('keeps muted legible as text on the page background', () => {
      const muted = tailwindColorScale('muted')['DEFAULT'];
      expect(muted, 'muted.DEFAULT is missing from tailwind.config.ts').toBeTruthy();

      const ratio = contrastRatio(muted, PAGE_BACKGROUND);
      expect(
        ratio,
        `muted (${muted}) on the page background ${PAGE_BACKGROUND} is ${ratio.toFixed(2)}:1, under the ${AA_TEXT_MIN}:1 WCAG 2.1 AA minimum for normal text`,
      ).toBeGreaterThanOrEqual(AA_TEXT_MIN);
    });

    it('keeps muted legible as text on a raised card', () => {
      const muted = tailwindColorScale('muted')['DEFAULT'];
      expect(muted, 'muted.DEFAULT is missing from tailwind.config.ts').toBeTruthy();

      const ratio = contrastRatio(muted, RAISED_CARD);
      expect(
        ratio,
        `muted (${muted}) on the raised card ${RAISED_CARD} is ${ratio.toFixed(2)}:1, under the ${AA_TEXT_MIN}:1 WCAG 2.1 AA minimum for normal text`,
      ).toBeGreaterThanOrEqual(AA_TEXT_MIN);
    });

    it('keeps muted legible as a label on a form field', () => {
      // The account form labels sit on the raised input surface, which is
      // lighter than any card. A muted value that only clears AA on the page
      // background still fails there -- it did, at 4.22:1.
      const muted = tailwindColorScale('muted')['DEFAULT'];
      expect(muted, 'muted.DEFAULT is missing from tailwind.config.ts').toBeTruthy();

      const ratio = contrastRatio(muted, RAISED_INPUT);
      expect(
        ratio,
        `muted (${muted}) on the form field surface ${RAISED_INPUT} is ${ratio.toFixed(2)}:1, under the ${AA_TEXT_MIN}:1 WCAG 2.1 AA minimum for normal text`,
      ).toBeGreaterThanOrEqual(AA_TEXT_MIN);
    });

    it('keeps the faintest label legible as text on a raised card', () => {
      const subtle = tailwindColorScale('muted')['subtle'];
      expect(subtle, 'muted.subtle is missing from tailwind.config.ts').toBeTruthy();

      const ratio = contrastRatio(subtle, RAISED_CARD);
      expect(
        ratio,
        `muted.subtle (${subtle}) on the raised card ${RAISED_CARD} is ${ratio.toFixed(2)}:1, under the ${AA_TEXT_MIN}:1 WCAG 2.1 AA minimum for normal text`,
      ).toBeGreaterThanOrEqual(AA_TEXT_MIN);
    });

    it('keeps the two muted levels as different values', () => {
      const muted = tailwindColorScale('muted');
      const defaultValue = muted['DEFAULT'];
      const subtle = muted['subtle'];

      // Collapsing them would erase the type hierarchy the ramp exists for.
      expect(
        defaultValue.toLowerCase(),
        `muted.DEFAULT and muted.subtle are both ${defaultValue} — the ramp needs two distinct levels`,
      ).not.toBe(subtle.toLowerCase());
    });

    it('keeps the faintest level dimmer than the secondary level', () => {
      const muted = tailwindColorScale('muted');
      const defaultValue = muted['DEFAULT'];
      const subtle = muted['subtle'];

      expect(
        contrastRatio(subtle, RAISED_CARD),
        `muted.subtle (${subtle}) must stay dimmer than muted (${defaultValue}) on the raised card`,
      ).toBeLessThan(contrastRatio(defaultValue, RAISED_CARD));
    });
  });
});
