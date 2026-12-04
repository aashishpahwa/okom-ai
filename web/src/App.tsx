/**
 * Routing and the global providers.
 *
 * Two worlds share one router. The public site ("/", "/login", the password pages)
 * renders for anyone; the product ("/app", "/onboarding", "/invite", "/w/:workspaceId/...")
 * requires a session and bounces to /login without one. Anything else is a 404, not a
 * redirect home: a silent bounce reads as though the link worked. Workspace-scoped routes live under /w/:workspaceId
 * so links are shareable and a reload lands where it left off.
 *
 * The provider order matters: toasts first so anything below can report, and the error
 * boundary outermost so a crash inside a provider still lands on a page rather than a
 * blank document.
 */
import {
  Navigate,
  Outlet,
  Route,
  BrowserRouter as Router,
  Routes,
  useLocation,
  useParams,
} from 'react-router-dom';
import { api } from '@/lib/api';
import { useSession } from '@/lib/auth';
import { useQuery } from '@/lib/useApi';
import { WorkspaceProvider, lastWorkspaceId, useWorkspaces } from '@/context/WorkspaceContext';
import { Shell } from '@/components/Shell';
import { ErrorBoundary } from '@/components/ErrorBoundary';
import { ErrorNote, FullPageSpinner, ToastProvider } from '@/components/ui';
import Landing from '@/pages/Landing';
import Login from '@/pages/Login';
import Invite from '@/pages/Invite';
import Admin from '@/pages/Admin';
import ForgotPassword from '@/pages/ForgotPassword';
import ResetPassword from '@/pages/ResetPassword';
import Onboarding from '@/pages/Onboarding';
import CampaignPage from '@/pages/Campaign';
import Campaigns from '@/pages/Campaigns';
import InboxPage from '@/pages/Inbox';
import NotFound from '@/pages/NotFound';
import Overview from '@/pages/Overview';
import Settings from '@/pages/Settings';
import ConnectAuthorize from '@/pages/ConnectAuthorize';

export default function App() {
  return (
    <ToastProvider>
      <ErrorBoundary>
        <Router>
          <Routes>
            <Route path="/" element={<Landing />} />
            <Route path="/login" element={<Login />} />
            <Route path="/forgot-password" element={<ForgotPassword />} />
            <Route path="/reset-password" element={<ResetPassword />} />
            <Route element={<RequireSession />}>
              <Route path="/app" element={<LandingRedirect />} />
              <Route path="/invite" element={<Invite />} />
              {/* An MCP client (Claude, Codex) asking to connect. Outside the workspace
                  shell: the request names no workspace until the person picks one. */}
              <Route path="/connect/authorize" element={<ConnectAuthorize />} />
              {/* Outside the workspace routes on purpose: an operator with no workspace
                  of their own is the normal case, since the first one is gated by the
                  very list they are here to operate. */}
              <Route element={<RequireOperator />}>
                <Route path="/admin" element={<Admin />} />
              </Route>
              <Route path="/onboarding" element={<Onboarding />} />
              <Route path="/w/:workspaceId/*" element={<WorkspaceRoutes />} />
            </Route>
            <Route path="*" element={<NotFound />} />
          </Routes>
        </Router>
      </ErrorBoundary>
    </ToastProvider>
  );
}

/** Everything under the product needs a signed-in user. */
function RequireSession() {
  const { data: session, isPending } = useSession();
  const location = useLocation();

  if (isPending) return <FullPageSpinner label="Signing you in" />;
  // Require an actual user, not merely a non-null response. When the auth service is
  // unreachable or misconfigured the client can hand back an object with no user, and
  // treating that as signed in would show the app to someone who never authenticated.
  if (!session?.user) {
    // Keep the query string: the consent page's whole request rides in it.
    return (
      <Navigate to="/login" replace state={{ from: location.pathname + location.search }} />
    );
  }
  return <Outlet />;
}

/**
 * The operator console is not a page for everyone else.
 *
 * The API already refuses a non-operator, but rendering the console first and letting the
 * request fail showed the whole screen (the invite form, the filters, the wording) to
 * anyone who typed /admin. That is a 404 for them: the page should not look as though it
 * exists. `is_admin` here decides only whether the console is drawn; every admin route
 * still re-checks server side.
 */
function RequireOperator() {
  const { data: me, loading, error, refetch } = useQuery(() => api.me(), []);

  if (loading && !me) return <FullPageSpinner label="Checking your access" />;
  if (error && !me) {
    return (
      <div className="flex min-h-screen items-center justify-center p-6">
        <div className="w-full max-w-sm space-y-3">
          <ErrorNote onRetry={() => void refetch()}>{error}</ErrorNote>
        </div>
      </div>
    );
  }
  if (!me?.is_admin) return <NotFound />;
  return <Outlet />;
}

function WorkspaceRoutes() {
  const { workspaceId } = useParams();

  return (
    <WorkspaceProvider workspaceId={workspaceId}>
      <Routes>
        <Route element={<Shell />}>
          <Route index element={<Overview />} />
          <Route path="settings" element={<Settings />} />
          <Route path="inbox" element={<InboxPage />} />
          <Route path="campaigns" element={<Campaigns />} />
          <Route path="campaigns/:campaignId" element={<CampaignPage />} />
          {/* Anything else under a workspace is a real 404, not an empty shell. */}
          <Route path="*" element={<NotFound />} />
        </Route>
      </Routes>
    </WorkspaceProvider>
  );
}

/** Sends the user to their last workspace, their first one, or onboarding. */
function LandingRedirect() {
  return (
    <WorkspaceProvider>
      <ResolveLanding />
    </WorkspaceProvider>
  );
}

function ResolveLanding() {
  const { workspaces, loading, error, refresh } = useWorkspaces();

  if (loading) return <FullPageSpinner label="Loading your workspaces" />;

  // A failed workspace list used to fall through to onboarding, which invited the user to
  // create a second workspace because we could not read the first one.
  if (error) {
    return (
      <div className="flex min-h-screen items-center justify-center p-6">
        <div className="w-full max-w-sm space-y-3">
          <ErrorNote onRetry={() => void refresh()}>{error}</ErrorNote>
        </div>
      </div>
    );
  }

  // No workspace yet: the invite page decides between "enter a code" and onboarding,
  // because only it knows whether the closed-beta gate is on for this account.
  if (workspaces.length === 0) return <Navigate to="/invite" replace />;

  const remembered = lastWorkspaceId();
  const target = workspaces.find((w) => w.id === remembered) ?? workspaces[0];
  return <Navigate to={`/w/${target.id}`} replace />;
}
