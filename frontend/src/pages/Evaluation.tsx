import { useMemo, useState } from 'react';
import { api } from '../api';
import { Icon, type IconName } from '../components/Icon';
import { Meter } from '../components/Meter';
import { accuracyTone, confidenceNote, heat, OUTCOMES, pct, perDoc, showValue, tagLabel } from '../evalview';
import { fmtDateTime, humanize, workflowLabel } from '../format';
import { usePoll } from '../hooks';
import type { EvalCaseResult, EvalConfusion, EvalEngine, EvalOutcome, EvalReport } from '../types';

const INVOICE = 'invoice_to_approval';
const EMAIL = 'email_to_crm';
const CLAUDE_CMD = 'ANTHROPIC_API_KEY=your-key python -m app.evals --engine anthropic --save';

export default function Evaluation() {
  const poll = usePoll(() => api.evaluation(), [], 60000);
  const [pick, setPick] = useState<string | null>(null);
  const report = poll.data;
  if (!report) return <p className="muted">{poll.error ?? 'Scoring the engines…'}</p>;
  const engine = report.engines.find((e) => e.engine === pick) ?? report.engines[0];
  const total = report.dataset.cases.length;

  return (
    <div className="eval">
      <section className="panel">
        <div className="panel__body eval__intro">
          <h2 className="panel__title">How good is the AI, measured?</h2>
          <p>
            Handoff reads <strong>{total} invented documents</strong> ({report.dataset.counts[INVOICE] ?? 0} invoices,{' '}
            {report.dataset.counts[EMAIL] ?? 0} emails) whose correct answers were written by hand. Every engine answers all of them. Each answer
            is scored against the truth, then replayed through Handoff’s real checks and approval rules to see whether a person would have
            noticed a mistake.
          </p>
          <p className="muted">
            The set is deliberately hard: each document was written to cause one kind of trouble, so scores here are lower than on everyday mail.
            Use it to compare engines and find weak spots, not to predict a percentage.
          </p>
        </div>
      </section>

      <div className="eval__bar">
        {report.engines.length > 1 ? (
          <div className="seg" role="group" aria-label="Engine">
            {report.engines.map((e) => (
              <button key={e.engine} type="button" aria-pressed={e.engine === engine.engine} onClick={() => setPick(e.engine)}>{e.label}</button>
            ))}
          </div>
        ) : (
          <span className="chip chip--plain"><Icon name="sparkle" />{engine.label}</span>
        )}
        <span className="muted eval__meta">
          Scored {fmtDateTime(engine.generated_at)}, {engine.cases} documents{engine.mean_ms != null && `, ${perDoc(engine.mean_ms)} each`}
        </span>
      </div>

      {engine.stale && (
        <div className="callout callout--warn" role="status">
          <Icon name="alert" size={18} />
          <div><strong>Out of date</strong>This score was made on an older version of the documents. Run the command at the bottom again to refresh it.</div>
        </div>
      )}

      {report.engines.length > 1 && <Comparison engines={report.engines} />}
      <Headline engine={engine} />
      <SafetyNet engine={engine} />
      <div className="eval__cols">
        <FieldBars engine={engine} workflow={INVOICE} />
        <FieldBars engine={engine} workflow={EMAIL} />
      </div>
      {engine.workflows[EMAIL]?.confusion && <Matrices engine={engine} />}
      <Confidence engine={engine} />
      <Slices engine={engine} />
      <Failures engine={engine} report={report} />
      <ScoreClaude report={report} />
    </div>
  );
}

// ---------------------------------------------------------------- comparison
function Comparison({ engines }: { engines: EvalEngine[] }) {
  const rows: [string, (e: EvalEngine) => string][] = [
    ['Invoices: key fields right', (e) => `${pct(e.workflows[INVOICE]?.key_accuracy)} (${e.workflows[INVOICE]?.key_correct} of ${e.workflows[INVOICE]?.n})`],
    ['Emails: key fields right', (e) => `${pct(e.workflows[EMAIL]?.key_accuracy)} (${e.workflows[EMAIL]?.key_correct} of ${e.workflows[EMAIL]?.n})`],
    ['Silent errors', (e) => `${e.overall.silent_errors} of ${e.overall.wrong} wrong answers`],
    ['Wrong values that are not in the document', (e) => `${e.evidence.not_in_document} of ${e.evidence.wrong_values}`],
    ['Time per document', (e) => perDoc(e.mean_ms)],
  ];
  return (
    <section className="panel" style={{ overflow: 'hidden' }}>
      <div className="panel__head" style={{ paddingBottom: 12 }}>
        <h3 className="panel__title">Side by side</h3>
        <span className="panel__sub">Same documents, same scoring</span>
      </div>
      <div className="table-wrap" style={{ borderTop: '1px solid var(--line)' }}>
        <table className="table">
          <thead>
            <tr><th scope="col"><span className="sr-only">Measure</span></th>{engines.map((e) => <th key={e.engine} scope="col">{e.label}</th>)}</tr>
          </thead>
          <tbody>
            {rows.map(([label, f]) => (
              <tr key={label}><th scope="row" style={{ fontWeight: 500 }}>{label}</th>{engines.map((e) => <td key={e.engine} className="num">{f(e)}</td>)}</tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

// ---------------------------------------------------------------- headline numbers
function Headline({ engine }: { engine: EvalEngine }) {
  const { overall: o, evidence: ev } = engine;
  const caught = o.wrong - o.silent_errors;
  return (
    <section className="divided divided--kpis" aria-label="Headline results">
      <div className="kpi">
        <div className="kpi__label">Right where it matters</div>
        <div className="kpi__value num">{o.key_correct} of {engine.cases}</div>
        <div className="kpi__sub">{pct(o.key_accuracy)} of documents had every key field right</div>
      </div>
      <div className="kpi">
        <div className="kpi__label">Silent errors</div>
        <div className="kpi__value num" style={o.silent_errors ? { color: 'var(--crit)' } : undefined}>{o.silent_errors}</div>
        <div className="kpi__sub">Wrong answers that went straight through with nobody looking</div>
      </div>
      <div className="kpi">
        <div className="kpi__label">Mistakes a person or check saw</div>
        <div className="kpi__value num">{caught}</div>
        <div className="kpi__sub">Of {o.wrong} wrong answers, stopped by a check or sent for approval</div>
      </div>
      <div className="kpi">
        <div className="kpi__label">Invented values</div>
        <div className="kpi__value num">{ev.not_in_document} of {ev.wrong_values}</div>
        <div className="kpi__sub">Wrong values not in the document. Handoff sends these to a person. {ev.read_wrongly} others were real text read wrongly, which no document check can see</div>
      </div>
    </section>
  );
}

// ---------------------------------------------------------------- where wrong answers went
const OUTCOME_ICON: Record<EvalOutcome, IconName> = { stopped: 'ban', review: 'pause', auto: 'alert' };

function SafetyNet({ engine }: { engine: EvalEngine }) {
  return (
    <section className="panel" style={{ overflow: 'hidden' }}>
      <div className="panel__head" style={{ paddingBottom: 12 }}>
        <h3 className="panel__title">What happened to each answer</h3>
        <span className="panel__sub">Replayed through the real checks and approval rules</span>
      </div>
      <div className="eval__cols eval__cols--flush" style={{ borderTop: '1px solid var(--line)' }}>
        {[INVOICE, EMAIL].map((wf) => {
          const w = engine.workflows[wf];
          if (!w) return null;
          return (
            <div key={wf} className="table-wrap">
              <table className="table net">
                <caption className="net__title">{workflowLabel(wf)} <span className="muted">({w.n} documents)</span></caption>
                <thead><tr><th scope="col"><span className="sr-only">Outcome</span></th><th scope="col" className="r">Right</th><th scope="col" className="r">Wrong</th></tr></thead>
                <tbody>
                  {(Object.keys(OUTCOMES) as EvalOutcome[]).map((o) => (
                    <tr key={o}>
                      <th scope="row" style={{ fontWeight: 500 }}><span className="net__what"><Icon name={OUTCOME_ICON[o]} size={14} />{OUTCOMES[o].label}</span></th>
                      <td className="r">{w.routing[o].right}</td>
                      <td className={`r${o === 'auto' && w.routing[o].wrong ? ' net__bad' : ''}`}>{w.routing[o].wrong}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          );
        })}
      </div>
      <p className="eval__note muted">
        “Right” means every key field was correct. A wrong answer in the last row is a silent error: it was processed with no
        person involved. Invoices are stopped when they fail validation (missing fields, totals that do not add up) and sent for approval above
        the amount or below the confidence the rules set. Emails go to a person when they are complaints or low confidence.
      </p>
    </section>
  );
}

// ---------------------------------------------------------------- accuracy per field
function BarRow({ label, value, text, tag }: { label: string; value: number | null; text: string; tag?: string }) {
  return (
    <div className="bar-row">
      <div className="bar-row__label">{label}{tag && <span className="chip chip--plain bar-row__tag">{tag}</span>}</div>
      <Meter value={value ?? 0} tone={accuracyTone(value)} label={`${label} accuracy`} />
      <div className="bar-row__val num">{text}</div>
    </div>
  );
}

function FieldBars({ engine, workflow }: { engine: EvalEngine; workflow: string }) {
  const w = engine.workflows[workflow];
  if (!w) return null;
  return (
    <section className="panel">
      <div className="panel__head">
        <h3 className="panel__title">{workflowLabel(workflow)}: accuracy by field</h3>
      </div>
      <div className="panel__body">
        {w.fields.map((f) => (
          <BarRow key={f.key} label={f.label} value={f.accuracy} text={`${f.correct} of ${f.n}, ${pct(f.accuracy)}`} tag={f.key_field ? 'key' : undefined} />
        ))}
        {workflow === EMAIL && (
          <p className="muted eval__note" style={{ padding: 0 }}>
            Sender name, address and company are read by fixed rules in every mode, so they match across engines. The AI decides intent and priority.
          </p>
        )}
        {workflow === INVOICE && <p className="muted eval__note" style={{ padding: 0 }}>“Key” fields are the ones the workflow acts on.</p>}
      </div>
    </section>
  );
}

// ---------------------------------------------------------------- confusion matrices
function Matrix({ c, title }: { c: EvalConfusion; title: string }) {
  const rows = c.expected.map((label, i) => ({ label, i, total: c.matrix[i].reduce((a, b) => a + b, 0) })).filter((r) => r.total > 0);
  return (
    <div className="table-wrap">
      <table className="table table--compact cm">
        <caption className="net__title">{title}</caption>
        <thead>
          <tr>
            <th scope="col">Correct answer</th>
            {c.predicted.map((p) => <th key={p} scope="col" className="r">{humanize(p)}</th>)}
            <th scope="col" className="r">Got right</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.label}>
              <th scope="row" style={{ fontWeight: 600 }}>{humanize(r.label)} <span className="muted">({r.total})</span></th>
              {c.predicted.map((p, j) => {
                const n = c.matrix[r.i][j];
                const diag = p === r.label;
                const shade = Math.round(heat(n, r.total) * 40);
                return (
                  <td key={p} className={`r cm__cell${n ? '' : ' muted'}`} style={n ? { background: `color-mix(in srgb, var(${diag ? '--accent' : '--crit'}) ${shade}%, transparent)` } : undefined}>
                    {n || '·'}
                  </td>
                );
              })}
              <td className="r num">{pct(c.classes[r.i].recall)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Matrices({ engine }: { engine: EvalEngine }) {
  const conf = engine.workflows[EMAIL].confusion;
  if (!conf) return null;
  return (
    <section className="panel" style={{ overflow: 'hidden' }}>
      <div className="panel__head" style={{ paddingBottom: 12 }}>
        <h3 className="panel__title">Email: what it said versus the truth</h3>
        <span className="panel__sub" title="F1 balances how many of a kind the engine found against how often its guesses were right.">
          Average F1: intent {conf.intent.macro_f1 ?? 'n/a'}, priority {conf.priority.macro_f1 ?? 'n/a'}
        </span>
      </div>
      <div style={{ borderTop: '1px solid var(--line)' }}>
        <Matrix c={conf.intent} title="Intent" />
        <div style={{ borderTop: '1px solid var(--line)' }}><Matrix c={conf.priority} title="Priority" /></div>
      </div>
      <p className="eval__note muted">Blue cells are right answers. Red cells are mix-ups, shaded by how much of that row they take. Zeros show as dots.</p>
    </section>
  );
}

// ---------------------------------------------------------------- confidence
function Confidence({ engine }: { engine: EvalEngine }) {
  return (
    <section className="panel">
      <div className="panel__head">
        <h3 className="panel__title">Does confidence mean anything?</h3>
        <span className="panel__sub">How often the key fields were right, by the confidence the engine reported</span>
      </div>
      <div className="panel__body eval__cols">
        {[INVOICE, EMAIL].map((wf) => {
          const w = engine.workflows[wf];
          if (!w) return null;
          const note = confidenceNote(w.confidence);
          return (
            <div key={wf}>
              <h4 className="eval__sub">{workflowLabel(wf)}</h4>
              {w.calibration.map((b) => (
                <BarRow key={b.label} label={b.label} value={b.accuracy} text={b.n ? `${b.right} of ${b.n} right` : 'no answers'} />
              ))}
              {note && <p className="muted eval__note" style={{ padding: 0 }}>{note}</p>}
            </div>
          );
        })}
      </div>
    </section>
  );
}

// ---------------------------------------------------------------- slices
function Slices({ engine }: { engine: EvalEngine }) {
  const rows = Object.entries(engine.tags)
    .map(([tag, v]) => ({ tag, ...v, rate: v.n ? v.right / v.n : 0 }))
    .sort((a, b) => a.rate - b.rate || b.n - a.n);
  return (
    <section className="panel">
      <div className="panel__head">
        <h3 className="panel__title">Where it struggles</h3>
        <span className="panel__sub">Documents grouped by the trouble they were written to cause, worst first</span>
      </div>
      <div className="panel__body">
        {rows.map((r) => <BarRow key={r.tag} label={tagLabel(r.tag)} value={r.rate} text={`${r.right} of ${r.n} right`} />)}
      </div>
    </section>
  );
}

// ---------------------------------------------------------------- wrong answers, one by one
function Failures({ engine, report }: { engine: EvalEngine; report: EvalReport }) {
  const [silentOnly, setSilentOnly] = useState(false);
  const text = useMemo(() => new Map(report.dataset.cases.map((c) => [c.id, c.text])), [report]);
  const wrong = engine.results.filter((r) => !r.key_correct);
  const rows = (silentOnly ? wrong.filter((r) => r.silent_error) : wrong)
    .slice()
    .sort((a, b) => Number(b.silent_error) - Number(a.silent_error));
  const labels = (r: EvalCaseResult) => engine.workflows[r.workflow].fields;
  /** The first wrong key fields in a few words, so the list can be scanned without opening every row. */
  const teaser = (r: EvalCaseResult) => labels(r)
    .filter((f) => f.key_field && !r.fields[f.key])
    .slice(0, 2)
    .map((f) => `${f.label}: ${showValue(f.key, r.output?.[f.key])} instead of ${showValue(f.key, r.expected[f.key])}`)
    .join('; ');
  return (
    <section className="panel" style={{ overflow: 'hidden' }}>
      <div className="panel__head" style={{ paddingBottom: 12 }}>
        <h3 className="panel__title">Every wrong answer</h3>
        <label className="eval__toggle">
          <input type="checkbox" checked={silentOnly} onChange={(e) => setSilentOnly(e.target.checked)} />
          Silent errors only
        </label>
      </div>
      {rows.length === 0 ? (
        <div className="empty" style={{ borderTop: '1px solid var(--line)' }}>
          <p className="empty__text">{wrong.length === 0 ? 'Every key field was right on every document.' : 'No silent errors.'}</p>
        </div>
      ) : (
        <div style={{ borderTop: '1px solid var(--line)' }}>
          {rows.map((r) => (
            <details key={r.id} className="fail">
              <summary>
                <span className="fail__id">{r.id}</span>
                <span className="muted fail__wf">{workflowLabel(r.workflow)}</span>
                <span className={`chip chip--${r.silent_error ? 'bad' : 'info'}`}>
                  <Icon name={OUTCOME_ICON[r.outcome]} />{OUTCOMES[r.outcome].label}
                </span>
                <span className="muted fail__what">{teaser(r)}</span>
              </summary>
              <div className="fail__body">
                <div className="table-wrap">
                <table className="table table--compact">
                  <thead><tr><th scope="col">Field</th><th scope="col">Correct</th><th scope="col">Engine said</th></tr></thead>
                  <tbody>
                    {labels(r).filter((f) => !r.fields[f.key]).map((f) => (
                      <tr key={f.key}>
                        <th scope="row" style={{ fontWeight: 600 }}>{f.label}{f.key_field && <span className="chip chip--plain bar-row__tag">key</span>}</th>
                        <td>{showValue(f.key, r.expected[f.key])}</td>
                        <td className={r.output?.[f.key] == null ? 'muted' : undefined}>
                          {showValue(f.key, r.output?.[f.key])}
                          {r.not_in_document.includes(f.key) && <span className="chip chip--warn bar-row__tag">not in the document</span>}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                </div>
                <p className="eval__note muted" style={{ padding: '8px 0' }}>
                  {r.outcome === 'auto'
                    ? `Nothing stopped it: confidence ${r.confidence ?? 'n/a'} and no rule matched.`
                    : `${OUTCOMES[r.outcome].label}: ${r.reason ?? 'no answer'}.`}
                  {r.tags.length > 0 && ` Written to test: ${r.tags.map(tagLabel).join(', ').toLowerCase()}.`}
                </p>
                <pre className="doc" tabIndex={0} aria-label={`Document ${r.id}`}>{text.get(r.id)}</pre>
              </div>
            </details>
          ))}
        </div>
      )}
    </section>
  );
}

// ---------------------------------------------------------------- how to add Claude
function ScoreClaude({ report }: { report: EvalReport }) {
  const claude = report.engines.filter((e) => e.engine !== 'heuristic');
  return (
    <section className="panel">
      <div className="panel__head">
        <h3 className="panel__title">{claude.length ? 'Score Claude again' : 'Claude has not been scored yet'}</h3>
      </div>
      <div className="panel__body eval__intro">
        <p>
          {report.claude_configured
            ? 'A Claude key is set. Scoring makes one API call per document and saves the result here.'
            : 'Set an Anthropic API key in your environment, then score Claude on the same documents. It makes one API call per document and saves the result here.'}
          {' '}It is done from the command line, not from this page, so that visitors can never spend API credit.
        </p>
        <pre className="code" tabIndex={0}>{CLAUDE_CMD}</pre>
        <p className="muted">
          Add <code>--model</code> to compare models. Results are saved in <code>eval/results/</code>; commit them to keep them. To test your own
          documents, add them to <code>eval/docs/</code> and <code>eval/labels.json</code>.
        </p>
      </div>
    </section>
  );
}
