/**
 * 404.
 *
 * Previously any unmatched path under a workspace rendered an empty shell with no content
 * and no explanation, which is indistinguishable from a broken page. It now also answers
 * unmatched public paths, which used to be redirected to the homepage: a silent bounce
 * looks like the link worked and the site forgot where you were going.
 *
 * Inside a workspace it sits in the Shell and only needs to fill the content area. On a
 * public path there is no Shell around it, so it draws its own page and wordmark.
 */
import { Link, useParams } from 'react-router-dom';
import { ArrowRight } from 'lucide-react';
import { Eyebrow, Logo } from '@/components/Brand';
import { cx } from '@/components/ui';

export default function NotFound() {
  const { workspaceId } = useParams();
  const inWorkspace = Boolean(workspaceId);

  return (
    <div className={cx('flex flex-col', inWorkspace ? 'min-h-[60vh]' : 'min-h-screen px-6 py-8 lg:px-10')}>
      {!inWorkspace && (
        <div className="flex items-center justify-between">
          <Logo />
          <Link
            to="/"
            className="font-mono text-xs uppercase tracking-widest text-ink-subtle transition-colors hover:text-ink"
          >
            Back to site
          </Link>
        </div>
      )}

      <div className="flex flex-1 items-center justify-center p-6">
        <div className="max-w-md">
          <Eyebrow n="404">Not found</Eyebrow>
          <h1 className="h-section text-ink">
            This page
            <br />
            does not exist.
          </h1>
          <p className="mt-5 max-w-sm text-sm text-ink-muted">
            {inWorkspace
              ? 'The link may be out of date, or the campaign it pointed at was deleted.'
              : 'Check the address for a typo. If you followed a link here, it is out of date.'}
          </p>
          <Link to={inWorkspace ? `/w/${workspaceId}` : '/'} className="btn-primary mt-6">
            {inWorkspace ? 'Back to the dashboard' : 'Back to the homepage'} <ArrowRight size={15} />
          </Link>
        </div>
      </div>
    </div>
  );
}
