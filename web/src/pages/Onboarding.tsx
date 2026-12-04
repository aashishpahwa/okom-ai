/**
 * Onboarding.
 *
 * Name the workspace, give us your website, watch us read it, correct what we got wrong.
 *
 * The step that was broken before is the third one. It said "We are reading acme.com now"
 * and then never checked again — the research runs as a background job, so the user sat
 * looking at an empty form with a sentence claiming something was happening. This polls
 * until the job lands, shows the real state while it does, and handles the case where the
 * research fails rather than presenting the failure as a blank profile.
 */
import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { ArrowRight, Check, Globe, RefreshCw, TriangleAlert } from 'lucide-react';
import { ApiError } from '@/lib/api';
import { Logo } from '@/components/Brand';
import { api, type Brand, type Workspace } from '@/lib/api';
import { usePoll, errorMessage } from '@/lib/useApi';
import { BrandEditor } from '@/components/BrandEditor';
import { Button, Card, ErrorNote, Field, Spinner, cx } from '@/components/ui';

const RESEARCH_POLL_MS = 2500;

export default function Onboarding() {
  const navigate = useNavigate();
  const [step, setStep] = useState<1 | 2>(1);
  const [name, setName] = useState('');
  const [website, setWebsite] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [workspace, setWorkspace] = useState<Workspace | null>(null);
  const [brand, setBrand] = useState<Brand | null>(null);

  const researching = brand?.research_status === 'pending' || brand?.research_status === 'running';

  // Follow the background job until it finishes. Without this the review step shows an
  // empty profile forever on a site that takes more than a second to read.
  usePoll(
    () => {
      if (!workspace) return;
      api
        .getBrand(workspace.id)
        .then(setBrand)
        .catch(() => undefined);
    },
    RESEARCH_POLL_MS,
    researching,
  );

  async function createWorkspace(skipWebsite = false) {
    if (!name.trim()) {
      setError('Give your workspace a name.');
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const created = await api.createWorkspace(name.trim(), skipWebsite ? '' : website.trim());
      setWorkspace(created);

      if (skipWebsite || !website.trim()) {
        navigate(`/w/${created.id}`);
        return;
      }

      setBrand(await api.getBrand(created.id));
      setStep(2);
    } catch (err) {
      // The closed-beta gate. An account without a redeemed invite is sent to enter one
      // rather than shown a 403 it cannot act on.
      if (err instanceof ApiError && err.context.reason === 'beta_access_required') {
        navigate('/invite', { replace: true });
        return;
      }
      setError(errorMessage(err, 'Could not create the workspace'));
    } finally {
      setBusy(false);
    }
  }

  async function retryResearch() {
    if (!workspace || !brand) return;
    setBrand(await api.researchBrand(workspace.id, brand.id).catch(() => brand));
  }

  return (
    <div className="min-h-screen bg-canvas px-4 py-10 sm:py-16">
      <div className="mx-auto max-w-2xl space-y-8">
        <div className="flex items-center justify-center">
          <Logo />
        </div>

        <Steps current={step} />

        {step === 1 ? (
          <>
            <header className="text-center">
              <h1 className="h-sub text-ink">Set up your workspace</h1>
              <p className="mx-auto mt-1.5 max-w-md text-sm text-ink-muted">
                Two questions. The second one is what makes the emails sound like you rather
                than like a tool.
              </p>
            </header>

            <Card className="mx-auto max-w-md space-y-5 p-6">
              <Field label="Workspace name" required>
                <input
                  className="input"
                  value={name}
                  placeholder="e.g. Growth Team"
                  autoFocus
                  onChange={(event) => setName(event.target.value)}
                />
              </Field>

              <Field
                label="Your website"
                hint="We read it once to learn what you sell and who you sell to. You can edit or remove it later."
              >
                <div className="relative">
                  <Globe
                    size={15}
                    className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-ink-subtle"
                  />
                  <input
                    className="input pl-9"
                    value={website}
                    placeholder="yourcompany.com"
                    onChange={(event) => setWebsite(event.target.value)}
                    onKeyDown={(event) => event.key === 'Enter' && void createWorkspace()}
                  />
                </div>
              </Field>

              {error && <ErrorNote>{error}</ErrorNote>}

              <div className="flex items-center gap-3">
                <Button
                  variant="primary"
                  className="flex-1"
                  loading={busy}
                  onClick={() => void createWorkspace()}
                >
                  Continue <ArrowRight size={15} />
                </Button>
                <Button variant="ghost" disabled={busy} onClick={() => void createWorkspace(true)}>
                  Skip
                </Button>
              </div>
            </Card>
          </>
        ) : (
          workspace &&
          brand && (
            <>
              <header className="text-center">
                <h1 className="h-sub text-ink">
                  {researching ? 'Reading your site' : 'Here is what we found'}
                </h1>
                <p className="mx-auto mt-1.5 max-w-md text-sm text-ink-muted">
                  {researching
                    ? `Working through ${brand.website_url}. This usually takes a few seconds.`
                    : 'Check it over and fix anything we got wrong. Every email starts from this.'}
                </p>
              </header>

              {brand.research_status === 'failed' && (
                <div
                  className="flex items-start gap-2.5 rounded-xl border px-4 py-3"
                  style={{
                    color: 'var(--critical)',
                    background: 'var(--critical-soft)',
                    borderColor: 'var(--critical-soft)',
                  }}
                >
                  <TriangleAlert size={16} className="mt-0.5 shrink-0" />
                  <div className="min-w-0 flex-1 text-sm">
                    <div className="font-medium">We could not read that site</div>
                    <p className="mt-0.5 text-xs text-ink-muted">
                      {brand.research_error || 'It may be blocking automated readers.'} You can
                      fill the profile in yourself below, or try again.
                    </p>
                  </div>
                  <Button size="sm" icon={<RefreshCw size={13} />} onClick={() => void retryResearch()}>
                    Retry
                  </Button>
                </div>
              )}

              {researching ? (
                <Card className="flex items-center gap-3 p-6">
                  <Spinner size={18} />
                  <div className="text-sm text-ink-muted">
                    Reading the site and drafting your profile…
                  </div>
                </Card>
              ) : (
                <BrandEditor
                  workspaceId={workspace.id}
                  brand={brand}
                  showToggle={false}
                  showResearchError={false}
                  onSaved={setBrand}
                />
              )}

              <div className="flex justify-end">
                <Button variant="primary" onClick={() => navigate(`/w/${workspace.id}`)}>
                  {researching ? 'Skip and continue' : 'Continue'} <ArrowRight size={15} />
                </Button>
              </div>
            </>
          )
        )}
      </div>
    </div>
  );
}

function Steps({ current }: { current: 1 | 2 }) {
  const steps = ['Workspace', 'Brand profile'];
  return (
    <ol className="mx-auto flex max-w-xs items-center gap-2">
      {steps.map((label, index) => {
        const number = index + 1;
        const done = current > number;
        const active = current === number;
        return (
          <li key={label} className="flex flex-1 items-center gap-2">
            <span
              className={cx(
                'flex h-6 w-6 shrink-0 items-center justify-center rounded-md font-mono text-[10px] transition-colors',
                done || active ? 'bg-lime text-ink' : 'border border-line text-ink-subtle',
              )}
            >
              {done ? <Check size={12} /> : `0${number}`}
            </span>
            <span
              className={cx(
                'truncate text-xs',
                active ? 'font-medium text-ink' : 'text-ink-subtle',
              )}
            >
              {label}
            </span>
            {index < steps.length - 1 && <span className="h-px flex-1 bg-line" />}
          </li>
        );
      })}
    </ol>
  );
}
