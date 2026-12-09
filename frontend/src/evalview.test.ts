import { describe, expect, it } from 'vitest';
import { accuracyTone, confidenceNote, heat, pct, perDoc, showValue, tagLabel } from './evalview';

describe('evalview', () => {
  it('writes timings so a sub-millisecond engine does not read as zero', () => {
    expect(perDoc(0)).toBe('under 1 ms');
    expect(perDoc(6)).toBe('6 ms');
    expect(perDoc(1420)).toBe('1.4 s');
    expect(perDoc(null)).toBe('n/a');
  });

  it('writes percentages and handles missing values', () => {
    expect(pct(0.526)).toBe('53%');
    expect(pct(1)).toBe('100%');
    expect(pct(null)).toBe('n/a');
  });

  it('tones accuracy so a mostly-right field is not painted as a failure', () => {
    expect(accuracyTone(0.95)).toBe('ok');
    expect(accuracyTone(0.9)).toBe('ok');
    expect(accuracyTone(0.7)).toBe('warn');
    expect(accuracyTone(0.3)).toBe('bad');
    expect(accuracyTone(null)).toBe('ok');
  });

  it('names tags in words, with a readable fallback for new ones', () => {
    expect(tagLabel('eu-number-format')).toContain('European');
    expect(tagLabel('my-new-tag')).toBe('My new tag');
  });

  it('reads the confidence gap honestly', () => {
    expect(confidenceNote({ right: 0.95, wrong: 0.9 })).toMatch(/almost as confident/);
    expect(confidenceNote({ right: 0.95, wrong: 0.82 })).toMatch(/still high/);
    expect(confidenceNote({ right: 0.9, wrong: 0.4 })).toMatch(/clearly less confident/);
    expect(confidenceNote({ right: null, wrong: 0.4 })).toBeNull();
    expect(confidenceNote({ right: 0.9, wrong: null })).toBeNull();
  });

  it('shades only cells that have something in them', () => {
    expect(heat(0, 10)).toBe(0);
    expect(heat(3, 0)).toBe(0);
    expect(heat(1, 10)).toBeGreaterThan(0);
    expect(heat(10, 10)).toBe(1);
    expect(heat(5, 10)).toBeGreaterThan(heat(1, 10));
  });

  it('shows amounts with two decimals and absent values in words', () => {
    expect(showValue('total', 10174.5)).toBe('10,174.50');
    expect(showValue('total', null)).toBe('nothing');
    expect(showValue('invoice_number', 'GS-1')).toBe('GS-1');
    expect(showValue('priority', 'high')).toBe('high');
  });
});
