/**
 * The single-column frame the account pages share.
 *
 * Sign-in has its own two-column layout because it is also a pitch. These pages are not:
 * someone is here to finish one errand and leave, so the page is the errand and nothing
 * else, with the wordmark and a way back to sign-in.
 */
import type { ReactNode } from 'react';
import { Link } from 'react-router-dom';
import { Logo } from '@/components/Brand';

export function AuthShell({ children }: { children: ReactNode }) {
  return (
    <div className="flex min-h-screen flex-col px-6 py-8 lg:px-10">
      <div className="flex items-center justify-between">
        <Logo />
        <Link
          to="/login"
          className="font-mono text-xs uppercase tracking-widest text-ink-subtle transition-colors hover:text-ink"
        >
          Back to sign in
        </Link>
      </div>
      <div className="flex flex-1 items-center justify-center py-12">
        <div className="w-full max-w-sm space-y-7">{children}</div>
      </div>
    </div>
  );
}
