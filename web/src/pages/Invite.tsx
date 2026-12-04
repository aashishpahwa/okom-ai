/**
 * The closed-beta gate, from the user's side.
 *
 * A signed-in account with no workspace lands here. If the gate is off, or the account
 * already has access, it goes straight on to onboarding. Otherwise it is asked for an
 * invite code. A code captured at sign-up (see Login) is redeemed automatically so the
 * person who typed it once is not asked to type it again.
 */
import { useEffect, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { ArrowRight, KeyRound } from 'lucide-react';
import { api, ApiError } from '@/lib/api';
import { errorMessage } from '@/lib/useApi';
import { signOut, useSession } from '@/lib/auth';
import { Eyebrow, Logo, StatusPill } from '@/components/Brand';
import { Button, ErrorNote, Field, FullPageSpinner } from '@/components/ui';

export const PENDING_INVITE_KEY = 'okom_pending_invite';

export default function Invite() {
  const navigate = useNavigate();
  const { data: session } = useSession();
  const [checking, setChecking] = useState(true);
  const [code, setCode] = useState('');
  const [busy, setBusy] = useState(false);
  const [isAdmin, setIsAdmin] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;

    async function resolve() {
      try {
        const status = await api.betaStatus();
        if (cancelled) return;
        if (status.has_access) {
          navigate('/onboarding', { replace: true });
          return;
        }

        // A code typed at sign-up: redeem it now, silently, and move on.
        const pending = sessionStorage.getItem(PENDING_INVITE_KEY) ?? '';
        if (pending) {
          sessionStorage.removeItem(PENDING_INVITE_KEY);
          try {
            await api.redeemInvite(pending);
            if (!cancelled) navigate('/onboarding', { replace: true });
            return;
          } catch (err) {
            if (!cancelled) {
              setCode(pending);
              setError(errorMessage(err, 'That invite code did not work'));
            }
          }
        }
      } catch (err) {
        if (!cancelled) setError(errorMessage(err, 'Could not check your access'));
      } finally {
        if (!cancelled) setChecking(false);
      }
    }

    void resolve();
    return () => {
      cancelled = true;
    };
  }, [navigate]);

  // An operator lands here like anyone else: the flag lets them create their own code,
  // but the gate does not know that. Offer the console rather than a dead end.
  useEffect(() => {
    let cancelled = false;
    void api
      .me()
      .then((user) => !cancelled && setIsAdmin(user.is_admin))
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, []);

  async function redeem(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api.redeemInvite(code);
      navigate('/onboarding', { replace: true });
    } catch (err) {
      setError(
        err instanceof ApiError ? err.message : errorMessage(err, 'That invite code did not work'),
      );
    } finally {
      setBusy(false);
    }
  }

  if (checking) return <FullPageSpinner label="Checking your access" />;

  return (
    <div className="relative min-h-screen overflow-hidden">
      <div className="grid-bg pointer-events-none absolute inset-0" />
      <div className="relative mx-auto flex min-h-screen max-w-site flex-col px-6 lg:px-10">
        <header className="flex h-16 items-center justify-between">
          <Logo />
          <button
            className="font-mono text-xs uppercase tracking-widest text-ink-subtle transition-colors hover:text-ink"
            onClick={() => void signOut().then(() => navigate('/'))}
          >
            Sign out
          </button>
        </header>

        <div className="grid flex-1 items-center gap-12 py-16 lg:grid-cols-[1.2fr_1fr]">
          <div>
            <StatusPill className="mb-6">Closed beta</StatusPill>
            <Eyebrow n="01">Invite only</Eyebrow>
            <h1 className="h-section text-ink">
              You are in line.
              <br />
              <span className="serif-italic text-ink-muted">Have a code?</span>
            </h1>
            <p className="p-lead mt-6 max-w-lg text-ink-muted">
              Okom is open to a small number of teams while we harden the send path. Your
              account is created and signed in as {session?.user?.email}. It needs an invite
              code to open a workspace.
            </p>
            {isAdmin && (
              <p className="mt-5 text-sm text-ink-muted">
                You operate this list.{' '}
                <Link to="/admin" className="font-medium text-ink underline underline-offset-2">
                  Open the console
                </Link>{' '}
                and invite yourself.
              </p>
            )}
          </div>

          <form onSubmit={redeem} className="rounded-3xl border-[1.5px] border-ink/[0.08] bg-surface p-6 lg:p-8">
            <div className="mb-6 flex items-center gap-3">
              <span className="flex h-9 w-9 items-center justify-center rounded-full bg-lime">
                <KeyRound size={16} strokeWidth={2.5} />
              </span>
              <div>
                <div className="text-sm font-semibold text-ink">Redeem an invite</div>
                <div className="text-xs text-ink-muted">One code, one account. Codes look like OKOM-XXXX-XXXX-XXXX-XXXX.</div>
              </div>
            </div>

            <Field label="Invite code" required>
              <input
                className="input font-mono uppercase tracking-wider"
                value={code}
                autoFocus
                autoComplete="off"
                spellCheck={false}
                placeholder="OKOM-"
                onChange={(event) => setCode(event.target.value.toUpperCase())}
              />
            </Field>

            {error && (
              <div className="mt-4">
                <ErrorNote>{error}</ErrorNote>
              </div>
            )}

            <Button
              variant="primary"
              size="lg"
              type="submit"
              className="mt-5 w-full"
              loading={busy}
              disabled={code.trim().length < 4}
            >
              Open my workspace {!busy && <ArrowRight size={15} />}
            </Button>

            <p className="mt-5 text-xs leading-relaxed text-ink-subtle">
              No code yet? Requests are read by a person and invites go out in small batches.
              If you have not asked,{' '}
              <a href="/#access" className="text-ink underline underline-offset-2">
                request access
              </a>
              . If you have, there is nothing else to do.
            </p>
          </form>
        </div>
      </div>
    </div>
  );
}
