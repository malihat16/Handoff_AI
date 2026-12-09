import type { IconName } from './components/Icon';
import type { Evidence, EvidenceField, EvidenceStatus } from './types';

/**
 * How each kind of evidence is shown. Every status pairs an icon with a text label,
 * so colour is never the only thing that tells them apart.
 */
export const EVIDENCE_STATUS: Record<EvidenceStatus, { label: string; tone: 'good' | 'info' | 'warn' | 'neutral'; icon: IconName }> = {
  found: { label: 'In the document', tone: 'good', icon: 'check' },
  supported: { label: 'Backed by wording', tone: 'good', icon: 'search' },
  inferred: { label: 'AI judgement', tone: 'info', icon: 'sparkle' },
  not_found: { label: 'Not in the document', tone: 'warn', icon: 'alert' },
  missing: { label: 'Not found', tone: 'neutral', icon: 'circle' },
};

export interface Segment {
  text: string;
  /** Keys of every field whose evidence covers this stretch of text. Empty for plain text. */
  keys: string[];
}

const validSpan = (len: number) => ([a, b]: [number, number]) => Number.isInteger(a) && Number.isInteger(b) && a >= 0 && a < b && b <= len;

/** Cut the document at every span boundary so overlapping evidence can be rendered as nested-free pieces. */
export function segments(text: string, fields: EvidenceField[]): Segment[] {
  const ok = validSpan(text.length);
  const spans = fields.map((f) => ({ key: f.key, spans: f.spans.filter(ok) }));
  const cuts = new Set<number>([0, text.length]);
  for (const f of spans) for (const [a, b] of f.spans) { cuts.add(a); cuts.add(b); }
  const points = [...cuts].sort((x, y) => x - y);
  const out: Segment[] = [];
  for (let i = 0; i < points.length - 1; i++) {
    const [a, b] = [points[i], points[i + 1]];
    const keys = spans.filter((f) => f.spans.some(([s, e]) => s <= a && e >= b)).map((f) => f.key);
    const last = out[out.length - 1];
    if (last && last.keys.join() === keys.join()) last.text += text.slice(a, b);
    else out.push({ text: text.slice(a, b), keys });
  }
  return out;
}

export interface EvidenceSummary {
  /** Values that came with something to check (everything the AI returned). */
  present: number;
  /** Values that can be traced to the document, literally or through its wording. */
  traced: number;
  judged: number;
  suspect: EvidenceField[];
}

export function summarize(ev: Evidence): EvidenceSummary {
  const present = ev.fields.filter((f) => f.status !== 'missing').length;
  return {
    present,
    traced: ev.counts.found + ev.counts.supported,
    judged: ev.counts.inferred,
    suspect: ev.fields.filter((f) => f.status === 'not_found'),
  };
}

/** "Vendor", "Vendor and Total", "Vendor, Total and Tax". */
export function joinLabels(labels: string[]): string {
  if (labels.length <= 1) return labels.join('');
  return `${labels.slice(0, -1).join(', ')} and ${labels[labels.length - 1]}`;
}
