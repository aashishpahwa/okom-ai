/**
 * Set a new password from an emailed link.
 *
 * The link carries a one-use token in the query string. A missing token is its own state
 * rather than a failed submit, because arriving here without one usually means the link
 * was truncated by a mail client, and "request another" is the only useful answer.
 *
 * The confirmation field is checked before submitting, so a typo costs no round trip.
 */
import { useMemo, useState, type FormEvent } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { ArrowRight } from 'lucide-react';
import { authClient } from '@/lib/auth';
import { AuthShell } from '@/components/AuthShell';
import { Eyebrow } from '@/components/Brand';
import { Button, ErrorNote, Field, cx } from '@/components/ui';

// Better Auth's default minimum. Checked here so the failure is instant and specific.
const MIN_PASSWORD = 8;

export default function ResetPassword() {
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const token = useMemo(() => params.get('token') ?? '', [params]);

  const [password, setPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const tooShort = password.length > 0 && password.length < MIN_PASSWORD;
  const mismatch = confirm.length > 0 && confirm !== password;

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (tooShort || mismatch) return;

    setBusy(true);
    setError(null);
    try {
      const result = await authClient.resetPassword({ newPassword: password, token });
      if (result?.error) {
        setError(
          result.error.message ||
            'That link did not work. It may have been used already or expired.',
        );
        setBusy(false);
        return;
      }
      // Straight to sign-in rather than a success screen: the password is set, and the
      // only thing left to do is use it.
      navigate('/login', { replace: true });
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Something went wrong');
      setBusy(false);
    }
  }

  if (!token) {
    return (
      <AuthShell>
        <header>
          <Eyebrow n="01">Reset password</Eyebrow>
          <h1 className="h-sub text-ink">This link is incomplete.</h1>
          <p className="mt-3 text-sm leading-relaxed text-ink-muted">
            It is missing the one-use code that proves it came from your inbox. Mail clients
            sometimes cut long links in half. Ask for a fresh one and open it in a single click.
          </p>
        </header>
        <Link to="/forgot-password" className="btn-primary w-full">
          Send a new link <ArrowRight size={15} />
        </Link>
      </AuthShell>
    );
  }

  return (
    <AuthShell>
      <header>
        <Eyebrow n="02">Reset password</Eyebrow>
        <h1 className="h-sub text-ink">Pick a new one.</h1>
        <p className="mt-3 text-sm leading-relaxed text-ink-muted">
          This link works once. After it saves you will sign in with the new password.
        </p>
      </header>

      <form className="space-y-4" onSubmit={submit} noValidate>
        <Field
          label="New password"
          required
          error={tooShort ? `At least ${MIN_PASSWORD} characters.` : null}
          hint={!tooShort ? `At least ${MIN_PASSWORD} characters.` : undefined}
        >
          <input
            className={cx('input', tooShort && 'border-critical')}
            type="password"
            required
            autoFocus
            autoComplete="new-password"
            value={password}
            onChange={(event) => setPassword(event.target.value)}
          />
        </Field>

        <Field
          label="Confirm password"
          required
          error={mismatch ? 'These do not match.' : null}
        >
          <input
            className={cx('input', mismatch && 'border-critical')}
            type="password"
            required
            autoComplete="new-password"
            value={confirm}
            onChange={(event) => setConfirm(event.target.value)}
          />
        </Field>

        {error && <ErrorNote>{error}</ErrorNote>}

        <Button
          variant="primary"
          size="lg"
          type="submit"
          className="w-full"
          loading={busy}
          disabled={!password || !confirm || tooShort || mismatch}
        >
          Save and sign in
          {!busy && <ArrowRight size={15} />}
        </Button>
      </form>
    </AuthShell>
  );
}
