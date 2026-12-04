/**
 * The brand profile editor.
 *
 * Shared by onboarding (where it is the review screen) and Settings (where it is
 * permanent). It polls while research runs, then presents the result as an editable draft
 * rather than a finished fact — an unreviewed wrong profile silently degrades every email
 * the workspace ever sends, so the UI actively nudges the user to correct it.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { Check, Plus, RefreshCw, Sparkles, X } from 'lucide-react';
import { api, ApiError, type Brand } from '@/lib/api';
import { Badge, ErrorNote, Field, Spinner, Toggle } from '@/components/ui';

const POLL_INTERVAL_MS = 2500;
const RUNNING_STATUSES = ['pending', 'running'];

export function BrandEditor({
  workspaceId,
  brand: initialBrand,
  onSaved,
  showToggle = true,
  /** Off where the page around the editor already explains a failed research. */
  showResearchError = true,
}: {
  workspaceId: string;
  brand: Brand;
  onSaved?: (brand: Brand) => void;
  showToggle?: boolean;
  showResearchError?: boolean;
}) {
  const [brand, setBrand] = useState<Brand>(initialBrand);
  const [draft, setDraft] = useState<Brand>(initialBrand);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const dirty = useRef(false);

  const researching = RUNNING_STATUSES.includes(brand.research_status);

  // Poll while the background job runs. Stops as soon as it settles, so an idle Settings
  // page is not making a request every few seconds forever.
  useEffect(() => {
    if (!researching) return;

    let cancelled = false;
    const timer = setInterval(async () => {
      try {
        const fresh = await api.getBrand(workspaceId);
        if (cancelled) return;
        setBrand(fresh);
        // Never clobber text the user is in the middle of typing.
        if (!dirty.current) setDraft(fresh);
      } catch {
        /* transient; the next tick retries */
      }
    }, POLL_INTERVAL_MS);

    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [researching, workspaceId]);

  const update = useCallback((patch: Partial<Brand>) => {
    dirty.current = true;
    setSaved(false);
    setDraft((current) => ({ ...current, ...patch }));
  }, []);

  async function save() {
    setSaving(true);
    setError(null);
    try {
      const updated = await api.updateBrand(workspaceId, brand.id, {
        website_url: draft.website_url,
        company_name: draft.company_name,
        summary: draft.summary,
        what_we_sell: draft.what_we_sell,
        icp: draft.icp,
        tone_notes: draft.tone_notes,
        proof_points: draft.proof_points,
      });
      setBrand(updated);
      setDraft(updated);
      dirty.current = false;
      setSaved(true);
      onSaved?.(updated);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not save');
    } finally {
      setSaving(false);
    }
  }

  async function toggleUse(value: boolean) {
    setError(null);
    // Optimistic: the switch should feel instant.
    setDraft((c) => ({ ...c, use_in_emails: value }));
    try {
      const updated = await api.updateBrand(workspaceId, brand.id, { use_in_emails: value });
      setBrand(updated);
      setDraft((c) => ({ ...c, use_in_emails: updated.use_in_emails }));
      onSaved?.(updated);
    } catch (err) {
      setDraft((c) => ({ ...c, use_in_emails: !value }));
      setError(err instanceof ApiError ? err.message : 'Could not update the setting');
    }
  }

  async function rerun() {
    setError(null);
    try {
      setBrand(await api.researchBrand(workspaceId, brand.id));
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not start research');
    }
  }

  return (
    <div className="space-y-5">
      {showToggle && (
        <div className="card p-4">
          <Toggle
            checked={draft.use_in_emails}
            onChange={toggleUse}
            label="Use this profile when writing emails"
            description="Off means emails are written from the campaign brief and lead research only. Turn it off if you run outreach on a client's behalf rather than your own."
          />
        </div>
      )}

      <div className="card p-5 space-y-5">
        <div className="flex items-start justify-between gap-4">
          <div>
            <h3 className="text-sm font-semibold text-ink">Your company</h3>
            <p className="text-xs text-ink-subtle mt-0.5">
              This is what the AI knows about you when it writes.
            </p>
          </div>
          <div className="flex items-center gap-2">
            <Badge status={brand.research_status}>
              {researching ? (
                <>
                  <Spinner size={11} /> researching
                </>
              ) : (
                brand.research_status
              )}
            </Badge>
            {brand.source === 'auto' && !researching && brand.research_status === 'ready' && (
              <Badge status="auto">not reviewed</Badge>
            )}
            {brand.source === 'edited' && <Badge status="edited">reviewed</Badge>}
          </div>
        </div>

        {brand.research_status === 'failed' && showResearchError && (
          <ErrorNote>
            {brand.research_error || 'Research failed.'} You can fill this in by hand instead.
          </ErrorNote>
        )}

        {brand.source === 'auto' && brand.research_status === 'ready' && (
          <div
            className="flex items-start gap-2 rounded-lg border px-3 py-2 text-sm"
            style={{
              color: 'var(--caution)',
              background: 'var(--caution-soft)',
              borderColor: 'var(--caution-soft)',
            }}
          >
            <Sparkles size={15} className="mt-0.5 shrink-0" />
            <span>
              We drafted this from your website. Correcting it is the single most useful edit you
              can make: every email the platform sends for you is written from it.
            </span>
          </div>
        )}

        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Website">
            <div className="flex gap-2">
              <input
                className="input"
                value={draft.website_url}
                placeholder="yourcompany.com"
                onChange={(e) => update({ website_url: e.target.value })}
              />
              <button
                type="button"
                className="btn-secondary shrink-0"
                onClick={rerun}
                disabled={researching || !draft.website_url.trim()}
                aria-label="Re-read the site"
                title="Re-read the site"
              >
                <RefreshCw size={14} className={researching ? 'animate-spin' : ''} />
              </button>
            </div>
          </Field>

          <Field label="Company name">
            <input
              className="input"
              value={draft.company_name}
              placeholder="Your company name"
              onChange={(e) => update({ company_name: e.target.value })}
            />
          </Field>
        </div>

        <Field
          label="Summary"
          hint="One paragraph. What you do and who you serve, in plain language."
        >
          <textarea
            className="input min-h-[92px] resize-y"
            value={draft.summary}
            placeholder="What you do and who you serve, in a sentence or two."
            onChange={(e) => update({ summary: e.target.value })}
          />
        </Field>

        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="What you sell">
            <textarea
              className="input min-h-[72px] resize-y"
              value={draft.what_we_sell}
              onChange={(e) => update({ what_we_sell: e.target.value })}
            />
          </Field>
          <Field label="Who you sell to">
            <textarea
              className="input min-h-[72px] resize-y"
              value={draft.icp}
              onChange={(e) => update({ icp: e.target.value })}
            />
          </Field>
        </div>

        <Field label="Tone" hint="How you want to sound. Formal or casual, technical or plain.">
          <input
            className="input"
            value={draft.tone_notes}
            placeholder="Plain and direct. No hype."
            onChange={(e) => update({ tone_notes: e.target.value })}
          />
        </Field>

        <ProofPoints
          values={draft.proof_points}
          onChange={(proof_points) => update({ proof_points })}
        />

        {error && <ErrorNote>{error}</ErrorNote>}

        <div className="flex items-center gap-3 pt-1">
          <button className="btn-primary" onClick={save} disabled={saving}>
            {saving ? <Spinner size={14} /> : saved ? <Check size={14} /> : null}
            {saved && !saving ? 'Saved' : 'Save profile'}
          </button>
          {dirty.current && !saved && (
            <span className="text-xs text-ink-subtle">Unsaved changes</span>
          )}
        </div>
      </div>
    </div>
  );
}

function ProofPoints({
  values,
  onChange,
}: {
  values: string[];
  onChange: (values: string[]) => void;
}) {
  const [entry, setEntry] = useState('');

  function add() {
    const value = entry.trim();
    if (!value) return;
    onChange([...values, value]);
    setEntry('');
  }

  return (
    <Field
      label="Proof points"
      hint="Specific facts an email can cite: customer counts, named clients, results. Specific beats generic."
    >
      <div className="space-y-2">
        {values.length > 0 && (
          <div className="flex flex-wrap gap-2">
            {values.map((point, index) => (
              <span
                key={`${point}-${index}`}
                className="inline-flex items-center gap-1.5 text-xs bg-surface-hover border border-line-strong rounded-full pl-3 pr-1.5 py-1 text-ink-muted"
              >
                {point}
                <button
                  type="button"
                  aria-label={`Remove ${point}`}
                  className="text-ink-subtle hover:text-critical"
                  onClick={() => onChange(values.filter((_, i) => i !== index))}
                >
                  <X size={12} />
                </button>
              </span>
            ))}
          </div>
        )}
        <div className="flex gap-2">
          <input
            className="input"
            value={entry}
            placeholder="Used by 400 SaaS teams"
            onChange={(e) => setEntry(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') {
                e.preventDefault();
                add();
              }
            }}
          />
          <button type="button" className="btn-secondary shrink-0" onClick={add} aria-label="Add proof point">
            <Plus size={14} />
          </button>
        </div>
      </div>
    </Field>
  );
}
