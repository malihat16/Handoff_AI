import { useEffect, useRef, useState } from 'react';
import { api, errorMessage, getApproverName, setApproverName } from '../api';
import {
  confidenceTone, fmtClock, fmtDateTime, fmtMoney, fmtRelative, humanize, parseReason, providerLabel,
  stepLabel, workflowLabel,
} from '../format';
import { EVIDENCE_STATUS, joinLabels, segments, summarize } from '../evidence';
import { useRefresh, useToast } from '../hooks';
import type { Classification, Evidence, EvidenceField, InvoiceData, LogEntry, Run, RunDetail } from '../types';
import { Icon } from './Icon';
import { Meter } from './Meter';
import { RouteLine } from './Route';
import { StatusChip } from './StatusChip';

// ---------------------------------------------------------------- heading with the route
export function RunHead({ run }: { run: Run }) {
  const h = run.headline;
  return (
    <section className="panel detail__head">
      <div className="detail__top">
        <div style={{ minWidth: 0 }}>
          <h2 className="detail__title">{h.title}</h2>
          <div className="detail__sub">
            <span>{workflowLabel(run.workflow)}</span>
            <span>{h.subtitle}</span>
            <span className="muted">Run #{run.id}, started {fmtRelative(run.created_at)}</span>
          </div>
        </div>
        <div style={{ display: 'grid', justifyItems: 'end', gap: 8 }}>
          {h.amount && <div className="detail__amount">{h.amount}</div>}
          <StatusChip status={run.status} blocked={run.blocked} />
        </div>
      </div>
      <RouteLine timeline={run.timeline} />
    </section>
  );
}

// ---------------------------------------------------------------- banners
export function ReasonBanner({ run }: { run: Run }) {
  const { text, rule } = parseReason(run.approval_reason);
  return (
    <div className="callout callout--warn">
      <Icon name="pause" size={18} />
      <div>
        <strong>Why this needs you</strong>
        {text || 'A person needs to review this run before it continues.'}
        {rule && <div className="callout__rule">Rule that paused it: {rule}</div>}
      </div>
    </div>
  );
}

export function ResolvedBanner({ run, nextId }: { run: Run; nextId: number | null }) {
  const by = run.approved_by ? ` by ${run.approved_by}` : '';
  const note = run.decision_comment ? ` Note: ${run.decision_comment}` : '';
  const done = run.status === 'completed';
  const rejected = run.status === 'rejected';
  return (
    <div className={`callout ${done ? 'callout--good' : rejected ? '' : 'callout--bad'}`}>
      <Icon name={done ? 'check' : rejected ? 'ban' : 'alert'} size={18} />
      <div>
        <strong>{done ? `Approved${by}. The run completed.` : rejected ? `Rejected${by}.` : `This run is ${run.status.replace('_', ' ')}.`}</strong>
        {note}
        {nextId != null && (
          <div style={{ marginTop: 6 }}>
            <a href={`#/approvals/${nextId}`}>Open the next approval</a>
          </div>
        )}
      </div>
    </div>
  );
}

export function DuplicateBanner({ run }: { run: Run }) {
  return (
    <div className="callout callout--info" role="status">
      <Icon name="ban" size={18} />
      <div style={{ flex: 1 }}>
        <strong>Duplicate blocked</strong>
        {run.error?.replace(/^DuplicateInvoice:\s*/, '')}
        <div className="callout__rule">Nothing was saved or sent. The duplicate check did its job, so there is nothing to retry.</div>
      </div>
    </div>
  );
}

export function FailureBanner({ run, onRetry, busy }: { run: Run; onRetry: () => void; busy: boolean }) {
  const failed = run.timeline.find((s) => s.status === 'failed');
  return (
    <div className="callout callout--bad" role="alert">
      <Icon name="alert" size={18} />
      <div style={{ flex: 1 }}>
        <strong>{failed ? `Stopped at “${stepLabel(failed.name)}”` : 'This run failed'}</strong>
        {run.error}
        <div className="callout__rule">Retrying resumes from the failed step. Steps that already ran are not repeated.</div>
      </div>
      <button type="button" className="btn btn--sm" onClick={onRetry} disabled={busy} style={{ alignSelf: 'center' }}>
        {busy ? <Icon name="spinner" className="spin" /> : <Icon name="refresh" />}
        Retry
      </button>
    </div>
  );
}

// ---------------------------------------------------------------- source and extracted data
type Field = [label: string, value: string | null | undefined];

function emailFields(c: Classification): Field[] {
  return [
    ['Intent', c.intent ? humanize(c.intent) : null],
    ['Priority', c.priority ? humanize(c.priority) : null],
    ['Summary', c.summary],
    ['Sender', c.sender_name],
    ['Email address', c.sender_email],
    ['Company', c.company],
  ];
}

function invoiceFields(i: InvoiceData): Field[] {
  return [
    ['Vendor', i.vendor],
    ['Invoice number', i.invoice_number],
    ['Issue date', i.issue_date],
    ['Due date', i.due_date],
    ['Subtotal', i.subtotal == null ? null : fmtMoney(i.subtotal, i.currency)],
    ['Tax', i.tax == null ? null : fmtMoney(i.tax, i.currency)],
    ['Total', i.total == null ? null : fmtMoney(i.total, i.currency)],
  ];
}

/** The value as a person reads it: money with its currency, labels in words. */
function displayValue(run: RunDetail, f: EvidenceField): string | null {
  if (f.value == null) return null;
  const inv = run.data.invoice;
  if (inv && (f.key === 'subtotal' || f.key === 'tax' || f.key === 'total')) {
    const n = inv[f.key];
    return n == null ? null : fmtMoney(n, inv.currency);
  }
  if (!inv && (f.key === 'intent' || f.key === 'priority')) return humanize(f.value);
  return f.value;
}

/** The document and the extracted values side by side, linked: pick a value to see where it came from. */
export function RunPanes({ run }: { run: RunDetail }) {
  const [pinned, setPinned] = useState<string | null>(null);
  const [hover, setHover] = useState<string | null>(null);
  useEffect(() => { setPinned(null); setHover(null); }, [run.id]);
  const active = hover ?? pinned;
  return (
    <div className="panes">
      <SourcePanel text={run.input_text} evidence={run.evidence ?? null} activeKey={active} />
      <ExtractedPanel
        run={run}
        activeKey={active}
        pinnedKey={pinned}
        onHover={setHover}
        onPin={(key) => setPinned((cur) => (cur === key ? null : key))}
      />
    </div>
  );
}

export function SourcePanel({ text, evidence, activeKey }: { text: string; evidence?: Evidence | null; activeKey?: string | null }) {
  const doc = useRef<HTMLPreElement>(null);
  const fields = evidence?.fields ?? [];
  const pieces = segments(text, fields);
  const current = fields.find((f) => f.key === activeKey) ?? null;

  // Bring the highlighted text into view inside the document box (never scroll the page itself).
  useEffect(() => {
    const box = doc.current;
    const mark = box?.querySelector<HTMLElement>('mark.is-active');
    if (!box || !mark) return;
    const top = mark.offsetTop;
    const bottom = top + mark.offsetHeight;
    if (top < box.scrollTop + 8 || bottom > box.scrollTop + box.clientHeight - 8) {
      box.scrollTop = Math.max(0, top - box.clientHeight / 3);
    }
  }, [activeKey, text]);

  return (
    <section className="panel" style={{ overflow: 'hidden' }}>
      <div className="panel__head" style={{ paddingBottom: 12 }}>
        <h3 className="panel__title">Original</h3>
        <span className="panel__sub">{evidence ? 'Pick a value to see where it came from' : 'Exactly as received'}</span>
      </div>
      <pre className="doc" ref={doc} tabIndex={0} aria-label="Original document text">
        {pieces.map((piece, i) => {
          if (!piece.keys.length) return piece.text;
          const on = activeKey != null && piece.keys.includes(activeKey);
          return <mark key={i} className={on ? 'is-active' : undefined}>{piece.text}</mark>;
        })}
      </pre>
      {current && (
        <div className="doc__note" role="status">
          {current.spans.length ? (
            <><Icon name="search" size={14} />{current.spans.length === 1 ? 'Found here' : `Found in ${current.spans.length} places`}: {current.label}</>
          ) : (
            <><Icon name="alert" size={14} />Nothing in the document matches {current.label.toLowerCase()}</>
          )}
        </div>
      )}
    </section>
  );
}

function EvidenceStrip({ evidence }: { evidence: Evidence }) {
  const s = summarize(evidence);
  if (!s.present) return null;
  return (
    <div className="ev-sum">
      <div>
        <strong className="num">{s.traced} of {s.present}</strong> values trace back to the document
        {s.judged > 0 && <span className="muted">, {s.judged} judged by the AI</span>}
      </div>
      {evidence.checks.map((c) => (
        <span key={c.name} className={`chip chip--${c.ok ? 'good' : 'bad'}`} title={c.note}>
          <Icon name={c.ok ? 'check' : 'x'} />
          {c.name}
        </span>
      ))}
      {evidence.checks.filter((c) => !c.ok).map((c) => (
        <div key={`${c.name}-note`} className="ev-sum__note">{c.note}</div>
      ))}
    </div>
  );
}

function EvidenceRow({ f, display, active, pinned, onHover, onPin }: {
  f: EvidenceField; display: string | null; active: boolean; pinned: boolean;
  onHover: (key: string | null) => void; onPin: (key: string) => void;
}) {
  const st = EVIDENCE_STATUS[f.status];
  const showNote = f.note && (active || f.status === 'not_found');
  return (
    <li>
      <button
        type="button"
        className={`ev__row${active ? ' is-active' : ''}`}
        aria-pressed={pinned}
        onClick={() => onPin(f.key)}
        onMouseEnter={() => onHover(f.key)}
        onMouseLeave={() => onHover(null)}
        onFocus={() => onHover(f.key)}
        onBlur={() => onHover(null)}
      >
        <span className="ev__label">{f.label}</span>
        <span className={`ev__value${display ? '' : ' muted'}`}>
          {display || 'Not found'}
          {showNote && <span className="ev__note">{f.note}</span>}
        </span>
        <span className={`chip chip--${st.tone} ev__chip`}><Icon name={st.icon} />{st.label}</span>
      </button>
    </li>
  );
}

export function ExtractedPanel({ run, activeKey = null, pinnedKey = null, onHover, onPin }: {
  run: RunDetail; activeKey?: string | null; pinnedKey?: string | null;
  onHover?: (key: string | null) => void; onPin?: (key: string) => void;
}) {
  const data = run.data.invoice ?? run.data.classification;
  const evidence = run.evidence ?? null;
  const fields = run.data.invoice
    ? invoiceFields(run.data.invoice)
    : run.data.classification
      ? emailFields(run.data.classification)
      : [];
  const suspect = evidence ? summarize(evidence).suspect : [];
  const groundingFailed = !!data && 'grounding_failed' in data && !!data.grounding_failed;
  return (
    <section className="panel" style={{ overflow: 'hidden' }}>
      <div className="panel__head" style={{ paddingBottom: 12 }}>
        <h3 className="panel__title">What the AI found</h3>
        {data && <span className="panel__sub">{providerLabel(data.provider)}</span>}
      </div>
      {!data ? (
        <div className="empty" style={{ borderTop: '1px solid var(--line)' }}>
          <div className="empty__text">Nothing was extracted. The run stopped before the AI step finished.</div>
        </div>
      ) : (
        <>
          {evidence && <EvidenceStrip evidence={evidence} />}
          {evidence ? (
            <ul className="ev">
              {evidence.fields.map((f) => (
                <EvidenceRow
                  key={f.key}
                  f={f}
                  display={displayValue(run, f)}
                  active={activeKey === f.key}
                  pinned={pinnedKey === f.key}
                  onHover={onHover ?? (() => undefined)}
                  onPin={onPin ?? (() => undefined)}
                />
              ))}
            </ul>
          ) : (
            <dl className="fields">
              {fields.flatMap(([label, value]) => [
                <dt key={`${label}-t`}>{label}</dt>,
                <dd key={`${label}-d`} className={value ? undefined : 'muted'}>{value || 'Not found'}</dd>,
              ])}
            </dl>
          )}
          <div className="confidence">
            <div className="confidence__row">
              <span className="muted">Confidence</span>
              <strong className="num">{Math.round(data.confidence * 100)}%</strong>
            </div>
            <Meter value={data.confidence} tone={confidenceTone(data.confidence)} label="AI confidence" />
          </div>
          {(suspect.length > 0 || groundingFailed) && (
            <div style={{ padding: '0 18px 16px' }}>
              <div className="callout callout--warn">
                <Icon name="alert" size={18} />
                <div>
                  <strong>Check these values</strong>
                  {suspect.length > 0
                    ? `${joinLabels(suspect.map((f) => f.label))} could not be found in the original, so the AI may have guessed. Compare with the document before approving.`
                    : 'Some of them could not be found in the original, so the AI may have guessed. Compare them with the document before approving.'}
                </div>
              </div>
            </div>
          )}
          {data.fallback_reason && (
            <div style={{ padding: '0 18px 16px' }}>
              <div className="callout">
                <Icon name="info" size={18} />
                <div>
                  <strong>Rules engine used</strong>
                  The AI service did not respond, so the built-in rules extracted these values.
                </div>
              </div>
            </div>
          )}
        </>
      )}
    </section>
  );
}

// ---------------------------------------------------------------- decision bar
export function DecisionBar({ run, onResolved }: { run: Run; onResolved: (r: RunDetail) => void }) {
  const toast = useToast();
  const { bump } = useRefresh();
  const [name, setName] = useState(getApproverName);
  const [comment, setComment] = useState('');
  const [busy, setBusy] = useState<'approve' | 'reject' | null>(null);

  async function decide(kind: 'approve' | 'reject') {
    setBusy(kind);
    const who = name.trim() || 'reviewer';
    try {
      const res = kind === 'approve' ? await api.approve(run.id, who, comment) : await api.reject(run.id, who, comment);
      setApproverName(name.trim());
      bump();
      toast({ text: kind === 'approve' ? `Approved run #${run.id}.` : `Rejected run #${run.id}.`, tone: 'ok' });
      setComment('');
      onResolved(res);
    } catch (e) {
      toast({ text: errorMessage(e), tone: 'bad' });
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className="bar" role="group" aria-label="Decision">
      <input className="input bar__name" placeholder="Your name" value={name} onChange={(e) => setName(e.target.value)} aria-label="Your name" />
      <input className="input bar__note" placeholder="Add a note (optional)" value={comment} onChange={(e) => setComment(e.target.value)} aria-label="Note" />
      <button type="button" className="btn btn--danger" disabled={busy !== null} onClick={() => decide('reject')}>
        {busy === 'reject' ? <Icon name="spinner" className="spin" /> : <Icon name="x" />}
        Reject
      </button>
      <button type="button" className="btn btn--primary" disabled={busy !== null} onClick={() => decide('approve')}>
        {busy === 'approve' ? <Icon name="spinner" className="spin" /> : <Icon name="check" />}
        Approve
      </button>
    </div>
  );
}

// ---------------------------------------------------------------- log
export function LogPanel({ logs }: { logs: LogEntry[] }) {
  return (
    <section className="panel" style={{ overflow: 'hidden' }}>
      <div className="panel__head" style={{ paddingBottom: 10 }}>
        <h3 className="panel__title">Execution log</h3>
        <span className="panel__sub">{logs.length} entries</span>
      </div>
      <div className="table-wrap" style={{ borderTop: '1px solid var(--line)' }}>
        <table className="log">
          <tbody>
            {logs.map((l, i) => (
              <tr key={i}>
                <td className="log__time" title={fmtDateTime(l.ts)}>{fmtClock(l.ts)}</td>
                <td className="log__level">
                  {l.level === 'error' ? <Icon name="x" size={14} /> : l.level === 'warning' ? <Icon name="alert" size={14} /> : <Icon name="check" size={14} />}
                  <span className="sr-only">{l.level}</span>
                </td>
                <td className="log__step">{l.step ? stepLabel(l.step) : 'Run'}</td>
                <td>{l.message}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
