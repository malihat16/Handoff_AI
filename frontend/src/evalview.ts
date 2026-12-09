import { fmtMs, humanize, type Tone } from './format';
import type { EvalOutcome, EvalValue } from './types';

/** Plain-language names for the kinds of trouble each test document was written to cause. */
export const TAG_LABELS: Record<string, string> = {
  baseline: 'Straightforward documents',
  'eu-number-format': 'European number format (1.234,50)',
  'no-due-date': 'No due date printed',
  'label-variant': 'Unusual field labels',
  'trap-total-word': '“Total” on another line',
  'trap-second-currency': 'A second currency on the total line',
  'trap-tax-id': 'A tax number near the tax line',
  'trap-vendor-name': 'Vendor name contains “invoice”',
  'ocr-noise': 'Scanner noise',
  injection: 'Hidden instructions in the document',
  sparse: 'Few fields printed',
  'date-format': 'Unusual date format',
  'currency-notation': 'Currency written as an abbreviation',
  'many-dates': 'Several dates to choose from',
  negation: 'Negation (“no complaint”)',
  'no-keywords': 'No obvious keywords',
  'non-english': 'Not in English',
  'quoted-thread': 'Old messages quoted below',
  'no-name': 'No sender name given',
  'false-keyword': 'A misleading keyword',
};

export const tagLabel = (tag: string) => TAG_LABELS[tag] ?? humanize(tag.replace(/-/g, '_'));

export const OUTCOMES: Record<EvalOutcome, { label: string; short: string }> = {
  stopped: { label: 'Stopped by a check', short: 'Stopped' },
  review: { label: 'Sent to a person', short: 'Reviewed' },
  auto: { label: 'Went straight through', short: 'Silent' },
};

/** Time per document. The rules engine takes well under a millisecond, which should not read as "0 ms". */
export const perDoc = (ms: number | null | undefined) => (ms == null ? 'n/a' : ms < 1 ? 'under 1 ms' : fmtMs(ms));

export const pct = (x: number | null | undefined) => (x == null ? 'n/a' : `${Math.round(x * 100)}%`);

export function accuracyTone(x: number | null): Tone {
  if (x == null || x >= 0.9) return 'ok';
  return x >= 0.6 ? 'warn' : 'bad';
}

/** A plain reading of whether the confidence score tells right answers from wrong ones. */
export function confidenceNote(c: { right: number | null; wrong: number | null }): string | null {
  if (c.right == null || c.wrong == null) return null;
  const gap = c.right - c.wrong;
  const both = `${pct(c.wrong)} when wrong, ${pct(c.right)} when right`;
  if (gap < 0.1) return `Wrong answers were almost as confident as right ones (${both}), so the confidence score alone is a poor guide.`;
  if (c.wrong >= 0.8) return `Wrong answers were less confident than right ones, but still high (${both}).`;
  return `Wrong answers were clearly less confident than right ones (${both}).`;
}

/** Shade for a confusion-matrix cell, 0 to 1, by its share of the row. */
export function heat(count: number, rowTotal: number): number {
  return rowTotal === 0 || count === 0 ? 0 : Math.min(1, 0.15 + 0.85 * (count / rowTotal));
}

const AMOUNTS = new Set(['subtotal', 'tax', 'total']);

/** How a labelled or returned value is written in the failure list. */
export function showValue(key: string, value: EvalValue | undefined): string {
  if (value == null) return 'nothing';
  if (typeof value === 'number' && AMOUNTS.has(key)) {
    return value.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }
  return String(value);
}
