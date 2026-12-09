import { describe, expect, it } from 'vitest';
import { joinLabels, segments, summarize } from './evidence';
import type { Evidence, EvidenceField } from './types';

const field = (key: string, spans: [number, number][], status: EvidenceField['status'] = 'found'): EvidenceField => (
  { key, label: key, value: 'x', status, note: null, spans }
);

describe('segments', () => {
  const text = 'Total: 105.00 due';

  it('returns the whole text as plain when nothing is highlighted', () => {
    expect(segments(text, [])).toEqual([{ text, keys: [] }]);
  });

  it('cuts the text around a span and keeps the pieces in order', () => {
    const out = segments(text, [field('total', [[7, 13]])]);
    expect(out.map((s) => s.text)).toEqual(['Total: ', '105.00', ' due']);
    expect(out.map((s) => s.text).join('')).toBe(text);
    expect(out[1].keys).toEqual(['total']);
    expect(out[0].keys).toEqual([]);
  });

  it('records every field when evidence overlaps', () => {
    const out = segments(text, [field('summary', [[0, 13]]), field('total', [[7, 13]])]);
    expect(out.map((s) => [s.text, s.keys])).toEqual([
      ['Total: ', ['summary']],
      ['105.00', ['summary', 'total']],
      [' due', []],
    ]);
  });

  it('ignores spans that do not fit the text rather than throwing', () => {
    const out = segments(text, [field('bad', [[-1, 3], [5, 5], [10, 999], [8.5, 9]])]);
    expect(out).toEqual([{ text, keys: [] }]);
  });

  it('merges neighbours that carry the same keys', () => {
    const out = segments(text, [field('a', [[0, 5]]), field('a', [[5, 9]])]);
    expect(out.map((s) => s.keys.join())).toEqual(['a', '']);
  });
});

describe('summarize', () => {
  const ev: Evidence = {
    kind: 'invoice',
    fields: [field('vendor', [[0, 1]]), field('total', [], 'not_found'), field('tax', [], 'missing'), field('intent', [], 'inferred')],
    counts: { found: 1, supported: 0, inferred: 1, not_found: 1, missing: 1 },
    checks: [],
  };

  it('counts what can be traced, what was judged and what looks invented', () => {
    const s = summarize(ev);
    expect(s).toMatchObject({ present: 3, traced: 1, judged: 1 });
    expect(s.suspect.map((f) => f.key)).toEqual(['total']);
  });
});

describe('joinLabels', () => {
  it('reads as a sentence', () => {
    expect(joinLabels([])).toBe('');
    expect(joinLabels(['Vendor'])).toBe('Vendor');
    expect(joinLabels(['Vendor', 'Total'])).toBe('Vendor and Total');
    expect(joinLabels(['Vendor', 'Total', 'Tax'])).toBe('Vendor, Total and Tax');
  });
});
