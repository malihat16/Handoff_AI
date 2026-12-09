import { useEffect, useMemo, useState } from 'react';
import { api, errorMessage, getApproverName } from '../api';
import { Icon } from '../components/Icon';
import { fmtRelative, humanize, workflowLabel } from '../format';
import { useDemo, useRefresh, usePoll, useToast } from '../hooks';
import type { MailboxStatus, RuleCondition, WorkflowRules } from '../types';

// ---------------------------------------------------------------- mailbox
function Mailbox() {
  const toast = useToast();
  const demo = useDemo();
  const { bump } = useRefresh();
  const box = usePoll(() => api.mailbox(), [], 10000);
  const [busy, setBusy] = useState(false);
  const s: MailboxStatus | null = box.data;

  async function checkNow() {
    setBusy(true);
    try {
      const { result } = await api.pollMailbox();
      bump();
      toast({
        text: result.seen === 0
          ? 'Checked the inbox: no new mail.'
          : `Checked the inbox: ${result.runs} new ${result.runs === 1 ? 'run' : 'runs'}, ${result.duplicates} already seen, ${result.skipped} skipped.`,
        tone: 'ok',
        action: result.runs ? { label: 'See runs', href: '#/runs' } : undefined,
      });
    } catch (e) {
      toast({ text: errorMessage(e), tone: 'bad' });
      bump();
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="panel" aria-labelledby="mail-h">
      <div className="panel__head">
        <div>
          <h2 className="panel__title" id="mail-h">Mailbox</h2>
          <p className="panel__sub">New email in your inbox becomes a run on its own.</p>
        </div>
        {s?.configured && (
          <button type="button" className="btn btn--sm" onClick={() => void checkNow()} disabled={busy}>
            <Icon name={busy ? 'spinner' : 'refresh'} className={busy ? 'spin' : ''} />Check now
          </button>
        )}
      </div>
      <div className="panel__body">
        {!s ? (
          <p className="muted">{box.error ?? 'Loading…'}</p>
        ) : !s.configured && demo?.enabled ? (
          <p className="muted">
            Mailbox intake is switched off in the public demo, because other visitors would be able to read the mail.
            Run Handoff yourself to connect a real inbox.
          </p>
        ) : !s.configured ? (
          <div className="setup">
            <p>Not connected yet. Add your mailbox to the <code>.env</code> file (or your host’s environment settings) and restart:</p>
            <pre className="code">{`IMAP_HOST=imap.gmail.com\nIMAP_USER=you@gmail.com\nIMAP_PASSWORD=your-app-password`}</pre>
            <details className="faq-inline">
              <summary>How do I get a Gmail app password?</summary>
              <ol>
                <li>Turn on 2-Step Verification in your Google Account.</li>
                <li>Open Security, then App passwords, and create one named Handoff.</li>
                <li>Paste the 16-character password as <code>IMAP_PASSWORD</code>. Your normal password will not work.</li>
              </ol>
              <p className="muted">Outlook and other providers work too. Use their IMAP host name.</p>
            </details>
            <p className="muted">
              Emails with a PDF attached run as invoices (scanned PDFs are read with OCR). All other emails run as Email to CRM.
              Only unread mail from the last two days is picked up, and Handoff marks a message as read only after it has dealt with it.
            </p>
          </div>
        ) : (
          <div className="stack" style={{ gap: 14 }}>
            <dl className="facts">
              <div><dt>Connected as</dt><dd>{s.user}</dd></div>
              <div><dt>Server and folder</dt><dd>{s.host}, {s.folder}</dd></div>
              <div><dt>Last checked</dt><dd>{s.last_checked ? fmtRelative(s.last_checked) : 'Not yet'}, then every {s.poll_seconds} seconds</dd></div>
              <div><dt>Runs created</dt><dd className="num">{s.imported_total}</dd></div>
            </dl>
            {s.last_error && (
              <div className="callout callout--bad" role="alert">
                <Icon name="alert" size={18} />
                <div><strong>The last check failed</strong>{s.last_error}</div>
              </div>
            )}
            {s.recent.length === 0 ? (
              <p className="muted">No mail picked up yet. New unread mail will show up here.</p>
            ) : (
              <ul className="mailog">
                {s.recent.map((m, i) => (
                  <li key={`${m.at}-${i}`}>
                    <span className="mailog__main"><strong>{m.subject}</strong><span className="muted">{m.from}</span></span>
                    <span className={`mailog__out${m.ok ? '' : ' is-bad'}`}>{m.outcome}</span>
                    <span className="muted mailog__when">{fmtRelative(m.at)}</span>
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
      </div>
    </section>
  );
}

// ---------------------------------------------------------------- rules
interface CondDraft {
  enabled: boolean;
  num: string;
  topics: string[];
}
interface Draft {
  reason: string;
  minutes: string;
  conds: Record<number, CondDraft>;
}

const toDraft = (r: WorkflowRules): Draft => ({
  reason: r.reason,
  minutes: String(r.minutes_saved),
  conds: Object.fromEntries(
    r.conditions.map((c) => [c.index, {
      enabled: c.enabled,
      num: typeof c.value === 'number' ? String(c.value) : '',
      topics: Array.isArray(c.value) ? c.value : [],
    }]),
  ),
});

function problem(c: RuleCondition, d: CondDraft): string | null {
  if (c.kind === 'above' || c.kind === 'below') {
    const n = Number(d.num);
    if (d.num.trim() === '' || Number.isNaN(n)) return 'Enter a number.';
    if (n < (c.min ?? 0) || n > (c.max ?? Infinity)) return `Use a number from ${c.min ?? 0} to ${(c.max ?? 0).toLocaleString()}.`;
  }
  if (c.kind === 'one_of' && d.enabled && d.topics.length === 0) return 'Pick at least one topic, or turn this rule off.';
  return null;
}

function RuleCard({ rules, topics }: { rules: WorkflowRules; topics: string[] }) {
  const toast = useToast();
  const { bump } = useRefresh();
  const base = useMemo(() => toDraft(rules), [rules]);
  const [draft, setDraft] = useState<Draft>(base);
  const [busy, setBusy] = useState(false);
  useEffect(() => setDraft(base), [base]);

  const dirty = JSON.stringify(draft) !== JSON.stringify(base);
  const minutes = Number(draft.minutes);
  const minutesBad = draft.minutes.trim() === '' || !Number.isInteger(minutes) || minutes < 0 || minutes > 600;
  const reasonBad = draft.reason.trim() === '';
  const condProblems = rules.conditions.map((c) => problem(c, draft.conds[c.index]));
  const invalid = minutesBad || reasonBad || condProblems.some(Boolean);

  const setCond = (i: number, patch: Partial<CondDraft>) =>
    setDraft((d) => ({ ...d, conds: { ...d.conds, [i]: { ...d.conds[i], ...patch } } }));

  async function save() {
    setBusy(true);
    try {
      await api.saveRules(rules.workflow, {
        minutes_saved: minutes,
        reason: draft.reason.trim(),
        updated_by: getApproverName() || undefined,
        conditions: rules.conditions.map((c) => {
          const d = draft.conds[c.index];
          const out: { index: number; enabled: boolean; value?: number | string[] } = { index: c.index, enabled: d.enabled };
          if (c.kind === 'above' || c.kind === 'below') out.value = Number(d.num);
          if (c.kind === 'one_of') out.value = d.topics;
          return out;
        }),
      });
      bump();
      toast({ text: `Saved. New ${workflowLabel(rules.workflow)} runs will use these rules.`, tone: 'ok' });
    } catch (e) {
      toast({ text: errorMessage(e), tone: 'bad' });
    } finally {
      setBusy(false);
    }
  }

  async function reset() {
    setBusy(true);
    try {
      await api.resetRules(rules.workflow);
      bump();
      toast({ text: 'Back to the default rules.', tone: 'ok' });
    } catch (e) {
      toast({ text: errorMessage(e), tone: 'bad' });
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="panel" aria-labelledby={`rules-${rules.workflow}`}>
      <div className="panel__head">
        <div>
          <h3 className="panel__title" id={`rules-${rules.workflow}`}>{workflowLabel(rules.workflow)}</h3>
          <p className="panel__sub">Pause for a person when any rule below matches.</p>
        </div>
        {rules.customised && (
          <span className="chip chip--plain" title={rules.updated_at ?? ''}>
            Edited{rules.updated_by ? ` by ${rules.updated_by}` : ''}, {fmtRelative(rules.updated_at)}
          </span>
        )}
      </div>
      <div className="panel__body rules">
        {rules.conditions.map((c, n) => {
          const d = draft.conds[c.index];
          const err = condProblems[n];
          return (
            <div key={c.index} className={`rule${d.enabled ? '' : ' is-off'}`}>
              <label className="switch">
                <input type="checkbox" role="switch" checked={d.enabled} onChange={(e) => setCond(c.index, { enabled: e.target.checked })} />
                <span className="switch__track" aria-hidden="true" />
                <span className="sr-only">{c.label}</span>
              </label>
              <div className="rule__main">
                <div className="rule__label">{c.label}</div>
                {(c.kind === 'above' || c.kind === 'below') && (
                  <div className="rule__input">
                    <input
                      className="input num"
                      type="number"
                      inputMode="decimal"
                      min={c.min}
                      max={c.max}
                      step={c.step}
                      value={d.num}
                      disabled={!d.enabled}
                      aria-label={c.label}
                      aria-invalid={!!err}
                      onChange={(e) => setCond(c.index, { num: e.target.value })}
                    />
                    {c.hint && <span className="muted">{c.hint}</span>}
                  </div>
                )}
                {c.kind === 'one_of' && (
                  <div className="topics" role="group" aria-label={c.label}>
                    {(c.options ?? topics).map((t) => (
                      <label key={t} className={`topic${d.topics.includes(t) ? ' is-on' : ''}`}>
                        <input
                          type="checkbox"
                          checked={d.topics.includes(t)}
                          disabled={!d.enabled}
                          onChange={(e) => setCond(c.index, { topics: e.target.checked ? [...d.topics, t] : d.topics.filter((x) => x !== t) })}
                        />
                        {humanize(t)}
                      </label>
                    ))}
                  </div>
                )}
                {c.kind === 'other' && <div className="rule__input"><span className="muted">{c.hint ?? 'This rule is fixed.'}</span></div>}
                {err && d.enabled !== undefined && <div className="rule__err" role="alert">{err}</div>}
              </div>
            </div>
          );
        })}

        <div className="rules__more">
          <label className="field">
            Message shown to the approver
            <input className="input" value={draft.reason} maxLength={200} aria-invalid={reasonBad}
              onChange={(e) => setDraft((x) => ({ ...x, reason: e.target.value }))} />
          </label>
          <label className="field" style={{ maxWidth: 220 }}>
            Minutes saved per run
            <input className="input num" type="number" min={0} max={600} step={1} value={draft.minutes} aria-invalid={minutesBad}
              onChange={(e) => setDraft((x) => ({ ...x, minutes: e.target.value }))} />
          </label>
        </div>

        <div className="rules__foot">
          <p className="muted">Applies to new runs. Jobs already waiting keep the rule that paused them.</p>
          <div className="cluster">
            {rules.customised && <button type="button" className="btn btn--quiet" onClick={() => void reset()} disabled={busy}>Reset to defaults</button>}
            <button type="button" className="btn btn--primary" onClick={() => void save()} disabled={busy || !dirty || invalid}>
              {busy ? <Icon name="spinner" className="spin" /> : <Icon name="check" />}Save changes
            </button>
          </div>
        </div>
      </div>
    </section>
  );
}

export default function Settings() {
  const demo = useDemo();
  const rules = usePoll(() => api.rules(), [], 30000);
  return (
    <div className="settings">
      <Mailbox />
      <div className="stack" style={{ gap: 16 }}>
        <div>
          <h2 className="help__h" style={{ marginBottom: 4 }}>Approval rules</h2>
          <p className="muted" style={{ maxWidth: '64ch' }}>
            Decide what Handoff may finish on its own and what it must hand to a person.{' '}
            {demo?.enabled
              ? `In this public demo the rules are shared with other visitors, and they go back to the defaults every ${demo.reset_hours} hours.`
              : 'Changes are saved on the server and survive restarts.'}
          </p>
        </div>
        {!rules.data ? (
          <p className="muted">{rules.error ?? 'Loading rules…'}</p>
        ) : (
          rules.data.workflows.filter((w) => w.editable).map((w) => <RuleCard key={w.workflow} rules={w} topics={rules.data!.intents} />)
        )}
      </div>
    </div>
  );
}
