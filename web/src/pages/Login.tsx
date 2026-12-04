/**
 * Sign in and sign up.
 *
 * The form on the left; on the right, the three things the product actually does, which
 * is the last chance to explain them before the app takes over. Sign-up is open (Better
 * Auth owns it) but the product is closed beta: an invite code typed here is stashed and
 * redeemed the moment the session exists, so the person types it once.
 *
 * Password strength is checked before submitting rather than after a round trip, and the
 * submit button says what it is about to do.
 *
 * Google sits under the form rather than above it, so that in sign-up mode the invite
 * code has been typed before the browser leaves for the provider. It is the same account
 * either way: Better Auth links a Google identity to the email it returns.
 */
import { useEffect, useState } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { ArrowRight } from 'lucide-react';
import { signIn, signUp, useSession } from '@/lib/auth';
import { Eyebrow, Logo, Ordinal, StatusPill } from '@/components/Brand';
import { Button, ErrorNote, Field, cx } from '@/components/ui';
import { PENDING_INVITE_KEY } from '@/pages/Invite';

const HIGHLIGHTS = [
  {
    title: 'Describe it, do not build it',
    body: 'Say what outcome you want. Okom designs the campaign, finds the people, researches each one and writes the emails.',
  },
  {
    title: 'Every step is inspectable',
    body: 'See what each node found, what it dropped, and why. No black box between your brief and your leads.',
  },
  {
    title: 'Written per recipient',
    body: 'Emails are drafted from that lead’s own research at send time, not filled into a template.',
  },
];

// Better Auth's default minimum. Checked here so the failure is instant and specific.
const MIN_PASSWORD = 8;

/**
 * Google's four-colour G, inline.
 *
 * Not recoloured and not replaced with a monochrome glyph: Google's branding terms
 * require the mark as issued, which also means it is the one place on this page that is
 * not in the Okom palette.
 */
function GoogleMark() {
  return (
    <svg width="16" height="16" viewBox="0 0 48 48" aria-hidden="true">
      <path
        fill="#4285F4"
        d="M45.12 24.5c0-1.56-.14-3.06-.4-4.5H24v8.51h11.84c-.51 2.75-2.06 5.08-4.39 6.64v5.52h7.11c4.16-3.83 6.56-9.47 6.56-16.17z"
      />
      <path
        fill="#34A853"
        d="M24 46c5.94 0 10.92-1.97 14.56-5.33l-7.11-5.52c-1.97 1.32-4.49 2.1-7.45 2.1-5.73 0-10.58-3.87-12.31-9.07H4.34v5.7C7.96 41.07 15.4 46 24 46z"
      />
      <path
        fill="#FBBC05"
        d="M11.69 28.18c-.44-1.32-.69-2.73-.69-4.18s.25-2.86.69-4.18v-5.7H4.34A21.99 21.99 0 0 0 2 24c0 3.55.85 6.91 2.34 9.88l7.35-5.7z"
      />
      <path
        fill="#EA4335"
        d="M24 10.75c3.23 0 6.13 1.11 8.41 3.29l6.31-6.31C34.91 4.18 29.93 2 24 2 15.4 2 7.96 6.93 4.34 14.12l7.35 5.7c1.73-5.2 6.58-9.07 12.31-9.07z"
      />
    </svg>
  );
}

export default function Login() {
  const navigate = useNavigate();
  const location = useLocation();
  const { data: session } = useSession();
  const [mode, setMode] = useState<'signin' | 'signup'>(
    new URLSearchParams(location.search).get('mode') === 'signup' ? 'signup' : 'signin',
  );
  const [name, setName] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [invite, setInvite] = useState(new URLSearchParams(location.search).get('code') ?? '');
  const [busy, setBusy] = useState(false);
  const [googleBusy, setGoogleBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const signingUp = mode === 'signup';
  const passwordTooShort = signingUp && password.length > 0 && password.length < MIN_PASSWORD;

  const from = (location.state as { from?: string } | null)?.from;
  const destination = from && from !== '/login' ? from : '/app';

  // Better Auth sends the browser back here with `?error=` when a social sign-in fails.
  // Without this the page looked like the button had simply done nothing: the most common
  // case is an email that already has a password account, which Better Auth will not link
  // to a Google identity on its own.
  useEffect(() => {
    const reason = new URLSearchParams(location.search).get('error');
    if (!reason) return;
    setError(
      reason === 'account_not_linked'
        ? 'That Google address already has a password account here. Sign in with your password below, or reset it.'
        : `Google sign-in did not complete: ${reason.replace(/[_-]+/g, ' ')}.`,
    );
    // Clear it from the address bar so a refresh does not resurrect a stale message.
    navigate({ pathname: '/login', search: '' }, { replace: true, state: location.state });
  }, [location.search, location.state, navigate]);

  // Already signed in (or just became so): go where the caller wanted, else into the app.
  useEffect(() => {
    if (session?.user) navigate(destination, { replace: true });
  }, [session, navigate, destination]);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (passwordTooShort) return;

    setBusy(true);
    setError(null);
    try {
      // Stashed before the request so the redirect that follows a successful sign-up
      // finds it, whatever order the session hook and this handler resolve in.
      if (invite.trim()) sessionStorage.setItem(PENDING_INVITE_KEY, invite.trim().toUpperCase());

      const result = signingUp
        ? await signUp.email({ email, password, name: name || email.split('@')[0] })
        : await signIn.email({ email, password });

      if (result?.error) {
        sessionStorage.removeItem(PENDING_INVITE_KEY);
        setError(result.error.message || (signingUp ? 'Could not sign up' : 'Could not sign in'));
      }
      // On success the session hook re-renders the router into the app.
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Something went wrong');
    } finally {
      setBusy(false);
    }
  }

  async function continueWithGoogle() {
    setGoogleBusy(true);
    setError(null);
    try {
      // sessionStorage is per tab and Google redirects this tab back to us, so a code
      // typed above survives the round trip the same way it survives a password sign-up.
      if (invite.trim()) sessionStorage.setItem(PENDING_INVITE_KEY, invite.trim().toUpperCase());

      // Absolute URLs: auth runs on its own domain, so a relative path would resolve
      // against the auth service rather than the app.
      const result = await signIn.social({
        provider: 'google',
        callbackURL: `${window.location.origin}${destination}`,
        errorCallbackURL: `${window.location.origin}/login`,
      });

      // Reached only when the provider is not configured or the request failed. On
      // success this tab has already left for Google, so the button stays busy.
      if (result?.error) {
        sessionStorage.removeItem(PENDING_INVITE_KEY);
        setError(result.error.message || 'Could not continue with Google');
        setGoogleBusy(false);
      }
    } catch (err) {
      sessionStorage.removeItem(PENDING_INVITE_KEY);
      setError(err instanceof Error ? err.message : 'Could not continue with Google');
      setGoogleBusy(false);
    }
  }

  return (
    <div className="grid min-h-screen lg:grid-cols-2">
      {/* Form */}
      <div className="relative flex flex-col px-6 py-8 lg:px-10">
        <div className="flex items-center justify-between">
          <Logo />
          <Link to="/" className="font-mono text-xs uppercase tracking-widest text-ink-subtle transition-colors hover:text-ink">
            Back to site
          </Link>
        </div>

        <div className="flex flex-1 items-center justify-center py-12">
          <div className="w-full max-w-sm space-y-7">
            <header>
              <Eyebrow n={signingUp ? '02' : '01'}>{signingUp ? 'Create account' : 'Sign in'}</Eyebrow>
              <h1 className="h-sub text-ink">
                {signingUp ? 'Start with an invite.' : 'Welcome back.'}
              </h1>
              <p className="mt-3 text-sm leading-relaxed text-ink-muted">
                {signingUp
                  ? 'Okom is in closed beta. Create the account now; the invite code opens the workspace.'
                  : 'Sign in to pick up where your campaigns left off.'}
              </p>
            </header>

            <form className="space-y-4" onSubmit={submit} noValidate>
              {signingUp && (
                <Field label="Name">
                  <input
                    className="input"
                    value={name}
                    autoComplete="name"
                    placeholder="Your name"
                    onChange={(event) => setName(event.target.value)}
                  />
                </Field>
              )}

              <Field label="Email" required>
                <input
                  className="input"
                  type="email"
                  required
                  autoComplete="email"
                  autoFocus={!signingUp}
                  placeholder="you@company.com"
                  value={email}
                  onChange={(event) => setEmail(event.target.value)}
                />
              </Field>

              <Field
                label="Password"
                required
                error={passwordTooShort ? `At least ${MIN_PASSWORD} characters.` : null}
                hint={signingUp && !passwordTooShort ? `At least ${MIN_PASSWORD} characters.` : undefined}
              >
                <input
                  className={cx('input', passwordTooShort && 'border-critical')}
                  type="password"
                  required
                  autoComplete={signingUp ? 'new-password' : 'current-password'}
                  value={password}
                  onChange={(event) => setPassword(event.target.value)}
                />
              </Field>

              {!signingUp && (
                <div className="-mt-1 flex justify-end">
                  <Link
                    to="/forgot-password"
                    className="text-xs text-ink-muted underline underline-offset-2 transition-colors hover:text-ink"
                  >
                    Forgot your password?
                  </Link>
                </div>
              )}

              {signingUp && (
                <Field
                  label="Invite code"
                  hint="Optional here. Without one the account is created but the workspace stays locked until a code is redeemed."
                >
                  <input
                    className="input font-mono uppercase tracking-wider"
                    value={invite}
                    autoComplete="off"
                    spellCheck={false}
                    placeholder="OKOM-"
                    onChange={(event) => setInvite(event.target.value.toUpperCase())}
                  />
                </Field>
              )}

              {error && <ErrorNote>{error}</ErrorNote>}

              <Button
                variant="primary"
                size="lg"
                type="submit"
                className="w-full"
                loading={busy}
                disabled={!email || !password || passwordTooShort}
              >
                {signingUp ? 'Create account' : 'Sign in'}
                {!busy && <ArrowRight size={15} />}
              </Button>
            </form>

            <div className="flex items-center gap-3" aria-hidden="true">
              <span className="h-px flex-1 bg-line" />
              <span className="font-mono text-[10px] uppercase tracking-widest text-ink-subtle">or</span>
              <span className="h-px flex-1 bg-line" />
            </div>

            <Button
              variant="secondary"
              size="lg"
              type="button"
              className="w-full"
              loading={googleBusy}
              disabled={busy}
              icon={<GoogleMark />}
              onClick={() => void continueWithGoogle()}
            >
              Continue with Google
            </Button>

            <p className="text-sm text-ink-muted">
              {signingUp ? 'Already have an account?' : 'Invited but no account yet?'}{' '}
              <button
                className="font-medium text-ink underline underline-offset-2"
                onClick={() => {
                  setMode(signingUp ? 'signin' : 'signup');
                  setError(null);
                }}
              >
                {signingUp ? 'Sign in' : 'Create one'}
              </button>
            </p>
          </div>
        </div>
      </div>

      {/* What this is. Hidden on small screens, where it would push the form below the fold. */}
      <aside className="relative m-4 hidden flex-col justify-center overflow-hidden rounded-3xl bg-ink px-12 text-canvas lg:flex">
        <div className="max-w-md">
          <StatusPill inverted className="mb-8">
            Closed beta
          </StatusPill>
          <h2 className="h-section">
            Not sequences.
            <br />
            <span className="serif-italic text-lime">Campaigns.</span>
          </h2>
          <ul className="mt-10 divide-y divide-canvas/10 border-y border-canvas/10">
            {HIGHLIGHTS.map(({ title, body }, index) => (
              <li key={title} className="flex gap-4 py-5">
                <Ordinal n={index + 1} className="mt-1 opacity-60" />
                <div>
                  <div className="text-lg font-semibold leading-tight tracking-tight">{title}</div>
                  <p className="mt-1.5 text-sm leading-relaxed text-canvas/60">{body}</p>
                </div>
              </li>
            ))}
          </ul>
        </div>
      </aside>
    </div>
  );
}
