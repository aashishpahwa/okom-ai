/**
 * Ask for a password reset link.
 *
 * The confirmation never says whether the address has an account. Saying "no account with
 * that email" to an anonymous caller turns this form into a way to test which addresses
 * are registered, so the copy is written to be true either way and the page reports a
 * failure only when the request itself failed.
 */
import { useState, type FormEvent } from 'react';
import { Link } from 'react-router-dom';
import { ArrowRight, MailCheck } from 'lucide-react';
import { authClient } from '@/lib/auth';
import { AuthShell } from '@/components/AuthShell';
import { Eyebrow } from '@/components/Brand';
import { Button, ErrorNote, Field } from '@/components/ui';

export default function ForgotPassword() {
  const [email, setEmail] = useState('');
  const [busy, setBusy] = useState(false);
  const [sent, setSent] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const result = await authClient.requestPasswordReset({
        email,
        // Absolute: auth runs on its own domain, so a relative path would resolve against
        // the auth service rather than the app.
        redirectTo: `${window.location.origin}/reset-password`,
      });
      if (result?.error) {
        setError(result.error.message || 'Could not send the reset link');
      } else {
        setSent(true);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Something went wrong');
    } finally {
      setBusy(false);
    }
  }

  if (sent) {
    return (
      <AuthShell>
        <header>
          <Eyebrow n="01">Check your inbox</Eyebrow>
          <h1 className="h-sub text-ink">Sent, if that account exists.</h1>
          <p className="mt-3 flex items-start gap-2 text-sm leading-relaxed text-ink-muted">
            <MailCheck size={16} className="mt-0.5 shrink-0" />
            <span>
              We emailed a reset link to <span className="font-medium text-ink">{email}</span> if it
              has an account. The link is good for one use. Check spam before asking again.
            </span>
          </p>
        </header>
        <Link to="/login" className="btn-primary w-full">
          Back to sign in <ArrowRight size={15} />
        </Link>
      </AuthShell>
    );
  }

  return (
    <AuthShell>
      <header>
        <Eyebrow n="01">Reset password</Eyebrow>
        <h1 className="h-sub text-ink">Forgot it? That is fine.</h1>
        <p className="mt-3 text-sm leading-relaxed text-ink-muted">
          Type the email you signed up with and we will send a link that sets a new password.
        </p>
      </header>

      <form className="space-y-4" onSubmit={submit} noValidate>
        <Field label="Email" required>
          <input
            className="input"
            type="email"
            required
            autoFocus
            autoComplete="email"
            placeholder="you@company.com"
            value={email}
            onChange={(event) => setEmail(event.target.value)}
          />
        </Field>

        {error && <ErrorNote>{error}</ErrorNote>}

        <Button
          variant="primary"
          size="lg"
          type="submit"
          className="w-full"
          loading={busy}
          disabled={!email}
        >
          Send the link
          {!busy && <ArrowRight size={15} />}
        </Button>
      </form>

      <p className="text-sm text-ink-muted">
        Remembered it?{' '}
        <Link to="/login" className="font-medium text-ink underline underline-offset-2">
          Sign in
        </Link>
      </p>
    </AuthShell>
  );
}
