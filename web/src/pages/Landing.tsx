/**
 * The public homepage. Direction B from the design canvas: pixel editorial.
 *
 * A flat cream page with a faint grid, pixel clusters at the edges, a huge lowercase
 * headline with a selection-handle label above it and a serif italic line under it.
 * Blocks are flat and sharp-cornered; only buttons are pills.
 *
 * The copy is deliberately direct and utility-first: every line says what the product
 * does for the reader, in their words, never what it is architecturally. Okom is a swarm
 * of agents, and the roster section says so plainly, but the headline sells the outcome.
 * If you are tempted to write "agentic", "orchestration" or "department", write what it
 * does for them instead.
 *
 * Nothing here names a customer or quotes a metric we have not measured. The lead counts
 * in the demo are illustrative and labelled as such. Every agent on the roster is one that
 * ships today; if you add one that does not, mark it and say so in the beta section.
 */
import {
  Fragment,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type FormEvent,
  type ReactNode,
} from 'react';
import { Link } from 'react-router-dom';
import { ArrowRight, ArrowUpRight, Check } from 'lucide-react';
import { api, type AccessRequest } from '@/lib/api';
import { errorMessage } from '@/lib/useApi';
import { useSession } from '@/lib/auth';
import { Logo } from '@/components/Brand';
import { cx } from '@/components/ui';

// ─── Page ────────────────────────────────────────────────────────────────────

/**
 * WebMCP: an agent driving the visitor's own browser (not our MCP server, which needs
 * sign-in) can submit the same access-request form a person would fill in by hand. The
 * API call is the same `api.requestAccess` the form below uses.
 */
declare global {
  interface Navigator {
    modelContext?: {
      provideContext: (context: {
        tools: {
          name: string;
          description: string;
          inputSchema: Record<string, unknown>;
          execute: (input: Record<string, unknown>) => Promise<unknown>;
        }[];
      }) => void;
    };
  }
}

function useWebMcpTools() {
  useEffect(() => {
    navigator.modelContext?.provideContext({
      tools: [
        {
          name: 'request_beta_access',
          description:
            "Request access to Okom's closed beta by submitting the homepage access-request " +
            'form on the visitor’s behalf. A person reads every request; an invite code ' +
            'follows by email if it is a fit.',
          inputSchema: {
            type: 'object',
            properties: {
              email: { type: 'string', description: 'Work email to send the invite code to' },
              name: { type: 'string', description: "The requester's name" },
              company: { type: 'string' },
              website: { type: 'string' },
              use_case: { type: 'string', description: 'What outreach this workspace would run' },
              monthly_volume: { type: 'string', description: 'Roughly how many contacts per month' },
            },
            required: ['email'],
          },
          async execute(input) {
            const body = input as AccessRequest;
            await api.requestAccess(body);
            return { sent: true, email: body.email };
          },
        },
      ],
    });
  }, []);
}

export default function Landing() {
  useEffect(() => {
    document.title = 'Okom by Koso | Outreach that builds itself';
  }, []);
  useWebMcpTools();

  return (
    <div className="grid-bg relative min-h-screen overflow-hidden bg-canvas text-ink">
      <SiteHeader />
      <main>
        <Hero />
        <ProductBlocks />
        <Swarm />
        <HowItWorks />
        <Agents />
        <Position />
        <Beta />
      </main>
      <SiteFooter />
    </div>
  );
}

// ─── Pixels ──────────────────────────────────────────────────────────────────

/**
 * A pixel cluster: a small bitmap drawn with 22px cells. `rows` is the bitmap, one
 * character per cell, `#` for the tone and `+` for its lighter shade. Decorative, so
 * aria-hidden, and shown only from `lg`: below that the headings wrap into the space a
 * cluster occupies and the two collide.
 */
function Pixels({
  rows,
  tone,
  className,
}: {
  rows: string[];
  tone: 'peri' | 'lime' | 'peach';
  className?: string;
}) {
  const fill = { peri: 'bg-peri', lime: 'bg-lime', peach: 'bg-peach' }[tone];
  const soft = { peri: 'bg-peri-soft', lime: 'bg-lime-soft', peach: 'bg-peach/50' }[tone];
  const cols = Math.max(...rows.map((r) => r.length));
  return (
    <div
      aria-hidden="true"
      className={cx('pointer-events-none absolute hidden lg:grid', className)}
      style={{ gridTemplateColumns: `repeat(${cols}, 22px)` }}
    >
      {rows.flatMap((row, y) =>
        row.padEnd(cols).split('').map((c, x) => (
          <span key={`${x}-${y}`} className={cx('h-[22px] w-[22px]', c === '#' && fill, c === '+' && soft)} />
        )),
      )}
    </div>
  );
}

const CLOUD_A = ['#.##..', '###.+.', '.#.+++', '+...#.', '..##..'];
const CLOUD_B = ['.##..#', '##..++', '.++#..', '..#...', '#..++.'];
const CLOUD_C = ['#.+...', '##..+.', '.+#...', '...##.'];
const CLOUD_D = ['..#..', '.###.', '#.#.+', '..++.', '.#...'];

// ─── Header ──────────────────────────────────────────────────────────────────

const NAV = [
  { label: 'product', href: '#product' },
  { label: 'the swarm', href: '#swarm' },
  { label: 'how it works', href: '#how' },
  { label: 'your agent', href: '#agents' },
  { label: 'beta', href: '#access' },
];

function SiteHeader() {
  const { data: session } = useSession();
  const signedIn = Boolean(session?.user);

  return (
    <header className="relative z-10 mx-auto flex max-w-site items-center justify-between px-5 py-6 sm:px-8 lg:px-[60px] lg:py-9">
      <Logo />
      <div className="flex items-center gap-5 sm:gap-8">
        <nav className="hidden items-center gap-7 whitespace-nowrap text-[15px] font-medium lg:flex" aria-label="Site">
          {NAV.map((item) => (
            <a key={item.href} href={item.href} className="transition-colors hover:text-ink-muted">
              {item.label}
            </a>
          ))}
          {!signedIn && (
            <Link to="/login" className="transition-colors hover:text-ink-muted">
              sign in
            </Link>
          )}
        </nav>
        {signedIn ? <Pill to="/app">Open app</Pill> : <Pill href="#access">Request access</Pill>}
      </div>
    </header>
  );
}

/** The ink pill. The one primary action, repeated down the page. */
function Pill({
  to,
  href,
  size = 'md',
  children,
  className,
}: {
  to?: string;
  href?: string;
  size?: 'md' | 'lg';
  children: ReactNode;
  className?: string;
}) {
  const classes = cx(
    'inline-flex items-center gap-2.5 rounded-full bg-ink font-medium text-canvas transition-colors hover:bg-brand-hover',
    size === 'lg' ? 'px-7 py-[18px] text-lg' : 'px-5 py-3 text-[15px]',
    className,
  );
  const arrow = <ArrowRight size={size === 'lg' ? 18 : 15} strokeWidth={2.25} className="text-lime" />;
  if (to) {
    return (
      <Link to={to} className={classes}>
        {children}
        {arrow}
      </Link>
    );
  }
  return (
    <a href={href} className={classes}>
      {children}
      {arrow}
    </a>
  );
}

// ─── Hero ────────────────────────────────────────────────────────────────────

function Hero() {
  return (
    <section className="relative mx-auto max-w-site px-5 pb-16 pt-10 sm:px-8 lg:px-[60px] lg:pb-24 lg:pt-16">
      <Pixels rows={CLOUD_A} tone="peri" className="left-4 top-4 lg:left-[60px]" />
      <Pixels rows={CLOUD_C} tone="peach" className="right-8 top-0 lg:right-[140px]" />
      <Pixels rows={CLOUD_B} tone="lime" className="bottom-10 right-4 lg:right-[80px]" />

      <div className="relative flex flex-col items-center gap-4 text-center">
        <SelectionLabel className="animate-reveal">Closed beta</SelectionLabel>

        <h1 className="animate-reveal font-display text-[clamp(52px,11vw,150px)] font-normal leading-[0.9] tracking-[-0.045em] [animation-delay:80ms]">
          outreach that
          <br />
          builds itself{' '}
          <span className="ml-2 hidden -translate-y-[0.35em] bg-lime px-3 py-1.5 align-middle text-[clamp(14px,1.8vw,26px)] font-medium tracking-[-0.01em] sm:ml-4 sm:inline-block">
            (invite only)
          </span>
        </h1>

        <p className="serif-italic mt-1 animate-reveal text-[clamp(34px,7vw,92px)] leading-none [animation-delay:160ms]">
          You approve. It sends.
        </p>

        <p className="mt-6 max-w-[700px] animate-reveal text-lg leading-[1.5] text-ink-muted [animation-delay:240ms] sm:text-xl">
          Write one sentence: who to reach, and what you want. Okom finds them, reads up
          on each one, writes every email from what it found and works the replies toward a
          meeting. You approve the list before anything sends.
        </p>

        <div className="mt-4 flex flex-wrap items-center justify-center gap-4 animate-reveal [animation-delay:320ms]">
          <Pill href="#access" size="lg">
            Request access
          </Pill>
          <a href="#product" className="inline-flex items-center gap-2 text-lg font-medium underline decoration-ink/30 underline-offset-[6px] transition-colors hover:decoration-ink">
            See it run
          </a>
        </div>

        <p className="mt-8 font-mono text-[11px] uppercase tracking-[0.14em] text-ink-subtle sm:text-xs">
          Your own mailbox · No templates · Every step inspectable
        </p>
      </div>
    </section>
  );
}

/** The mono label with selection handles at two corners, like a layer picked in a tool. */
function SelectionLabel({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <span
      className={cx(
        'relative inline-block bg-peri px-6 py-2 font-mono text-lg uppercase tracking-[0.12em] text-canvas sm:text-2xl lg:text-[30px]',
        className,
      )}
    >
      <span aria-hidden="true" className="absolute -left-1.5 -top-1.5 h-3 w-3 rounded-full bg-[#2d5bff]" />
      <span aria-hidden="true" className="absolute -bottom-1.5 -right-1.5 h-3 w-3 rounded-full bg-[#2d5bff]" />
      {children}
    </span>
  );
}

// ─── Product blocks ──────────────────────────────────────────────────────────

const DEMO_BRIEF =
  'Seed-stage fintech founders in the UK who raised in the last six months. Skip anyone we have emailed before. Three-step sequence, plain tone, from Priya’s mailbox.';

const DEMO_NODES = [
  { kind: 'serp_discovery', title: 'discover', count: '118 leads' },
  { kind: 'research_entity', title: 'research', count: '96 leads' },
  { kind: 'find_contact', title: 'verify', count: '74 leads' },
  { kind: 'filter_rules', title: 'filter', count: '41 leads' },
  { kind: 'human_review', title: 'you', count: 'waiting' },
  { kind: 'enroll_sequence', title: 'send', count: 'queued' },
];

/**
 * The signal frame: the three questions the researcher answers about every prospect
 * before a word is written. `asks` is the question, not the answer, because the answer
 * is different for every lead; the answers live on each lead in DEMO_LEADS. The keys
 * are real field names from a research node.
 */
const SIGNAL_FRAME = [
  { key: 'recent_funding', asks: 'what changed for them in the last few months' },
  { key: 'public_quote', asks: 'what they said about the problem, in their words' },
  { key: 'page_text', asks: 'what they sell and who they sell it to, from their own site' },
] as const;

type SignalKey = (typeof SIGNAL_FRAME)[number]['key'];

/** A run of email text, or a phrase the writer lifted from one of the three signals. */
type Segment = string | { key: SignalKey; text: string };

/**
 * Three founders from the same brief, and the first step each of them gets.
 *
 * The point of showing three is that they share nothing but the sender: a different
 * opener, a different length, a different ask, and a different signal left out when the
 * researcher found nothing to cite. Keep it that way. If two of these ever read as one
 * sentence with the nouns swapped, the block is arguing against itself.
 *
 * Each email is paragraphs of segments. A keyed segment is a phrase taken from that
 * signal, so the highlight in the email and the answer in the frame under it come from
 * one place and cannot drift apart. A signal with no keyed segment is shown as blank.
 */
const DEMO_LEADS: { name: string; email: Segment[][] }[] = [
  {
    name: 'Amara',
    email: [
      [
        'Hi Amara, saw the ',
        { key: 'recent_funding', text: 'Series A note on Friday' },
        '. Three underwriting teams told us the same thing you said on ',
        { key: 'public_quote', text: 'the Fintech Insider pod' },
        ' about ',
        { key: 'page_text', text: 'manual KYC eating a week per client' },
        '.',
      ],
      ['Is 20 minutes next week worth it to see how we cut that to a day?'],
    ],
  },
  {
    name: 'Jacob',
    email: [
      [
        'Jacob, quick one. Your site says you ',
        { key: 'page_text', text: 'underwrite invoice finance for sole traders' },
        ', and the ',
        { key: 'recent_funding', text: 'seed round you closed in May' },
        ' means a lot more of them to onboard. That is usually the point where KYC stops',
        ' being a chore and becomes a hiring plan.',
      ],
      [
        'We take a sole trader from a week to a day. Want a worked example on one of yours?',
        ' Fifteen minutes, any day next week.',
      ],
    ],
  },
  {
    name: 'Tara',
    email: [
      [
        'Your post about ',
        { key: 'public_quote', text: 'hiring a second compliance analyst before customer ten' },
        ' stuck with me, Tara. With ',
        { key: 'page_text', text: 'card issuing for gig platforms' },
        ' the checks pile up per worker, not per client, so it gets worse faster than it looks.',
      ],
      [
        'No call needed. Reply with roughly how many workers you onboard a month and I will',
        ' send back what a one-day turnaround looks like at that volume.',
      ],
    ],
  },
];

/** The phrase a lead's email took from a signal, or null when there was nothing to cite. */
function foundFor(lead: (typeof DEMO_LEADS)[number], key: SignalKey): string | null {
  for (const paragraph of lead.email) {
    for (const segment of paragraph) {
      if (typeof segment !== 'string' && segment.key === key) return segment.text;
    }
  }
  return null;
}

const TYPE_MS = 26;
const NODE_MS = 650;
const HOLD_MS = 4000;
const LEAD_MS = 6500;

function usePrefersReducedMotion(): boolean {
  return useMemo(
    () => typeof window !== 'undefined' && window.matchMedia('(prefers-reduced-motion: reduce)').matches,
    [],
  );
}

/** The brief types itself, then the nodes land one by one and stop at review. Loops. */
function useDemoTimeline() {
  const reduced = usePrefersReducedMotion();
  const [typed, setTyped] = useState(reduced ? DEMO_BRIEF.length : 0);
  const [built, setBuilt] = useState(reduced ? DEMO_NODES.length : 0);
  const timers = useRef<number[]>([]);

  useEffect(() => {
    if (reduced) return;
    let cancelled = false;
    const schedule = (fn: () => void, ms: number) => {
      timers.current.push(window.setTimeout(() => !cancelled && fn(), ms));
    };
    const run = () => {
      setTyped(0);
      setBuilt(0);
      let i = 0;
      const type = () => {
        i += 1;
        setTyped(i);
        if (i < DEMO_BRIEF.length) schedule(type, TYPE_MS);
        else schedule(build, 500);
      };
      let n = 0;
      const build = () => {
        n += 1;
        setBuilt(n);
        if (n < DEMO_NODES.length) schedule(build, NODE_MS);
        else schedule(run, HOLD_MS);
      };
      schedule(type, 500);
    };
    run();
    return () => {
      cancelled = true;
      timers.current.forEach((t) => window.clearTimeout(t));
      timers.current = [];
    };
  }, [reduced]);

  return { typed, built, typing: typed < DEMO_BRIEF.length };
}

/**
 * Which founder the email card is showing. It advances on its own, so a reader who never
 * touches the page still sees all three; a click pins one and stops the clock. Reduced
 * motion never auto-advances; a hidden tab does not advance either, so the card is on
 * the same founder when the reader comes back; and it holds while the pointer or focus
 * is on the card, so an email is never swapped out from under someone reading it.
 */
function useLeadRotation(count: number) {
  const reduced = usePrefersReducedMotion();
  const [index, setIndex] = useState(0);
  const [pinned, setPinned] = useState(false);
  const [held, setHeld] = useState(false);
  const rotating = !reduced && !pinned && !held;

  useEffect(() => {
    if (!rotating) return;
    let timer = 0;
    const arm = () => {
      timer = window.setTimeout(() => {
        if (document.visibilityState === 'hidden') arm();
        else setIndex((i) => (i + 1) % count);
      }, LEAD_MS);
    };
    arm();
    return () => window.clearTimeout(timer);
  }, [rotating, count, index]);

  const pick = (i: number) => {
    setIndex(i);
    setPinned(true);
  };

  return { index, pick, rotating, hold: setHeld };
}

/**
 * The rendered height of the email that is showing, so the card can slide between
 * lengths instead of jumping, or reserving the tallest email's space under the shortest.
 * The three emails overlap in one grid cell underneath; the card clips to the active one.
 */
function useActiveHeight(index: number) {
  const ref = useRef<HTMLParagraphElement>(null);
  const [height, setHeight] = useState<number>();
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const measure = () => setHeight(el.offsetHeight);
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, [index]);
  return { ref, height };
}

function ProductBlocks() {
  const { typed, built, typing } = useDemoTimeline();
  const { index, pick, rotating, hold } = useLeadRotation(DEMO_LEADS.length);
  const email = useActiveHeight(index);

  return (
    <section id="product" className="relative mx-auto max-w-site px-5 pb-10 sm:px-8 lg:px-[60px] lg:pb-16">
      <SectionHeading eyebrow="01 · what it does" title="what okom does" italic="with your outreach." />

      <div className="mt-10 grid gap-4 lg:grid-cols-2 lg:gap-5">
        {/* Brief to blueprint */}
        <div className="flex min-h-[560px] flex-col gap-5 bg-lime p-5 sm:p-8">
          <div className="flex flex-wrap items-baseline justify-between gap-3">
            <h3 className="font-display text-3xl font-normal tracking-[-0.03em] sm:text-[36px]">brief in. blueprint out.</h3>
            <span className="font-mono text-[11px] uppercase tracking-[0.14em] text-ink/60">illustrative counts</span>
          </div>
          <div className="border-[1.5px] border-ink bg-canvas px-5 py-4 text-[17px] leading-[1.4]">
            <span className="mb-2 block font-mono text-[11px] uppercase tracking-[0.14em] text-ink-subtle">
              your brief {typing ? '· typing' : '· sent'}
            </span>
            <span className="block min-h-[3.5em]">
              {DEMO_BRIEF.slice(0, typed)}
              {typing && <span className="ml-0.5 inline-block h-[1em] w-[2px] translate-y-[0.15em] animate-pulse bg-ink" />}
            </span>
          </div>
          <ol className="grid grid-cols-2 gap-px border-[1.5px] border-ink bg-ink sm:grid-cols-3">
            {DEMO_NODES.map((node, i) => {
              const visible = i < built;
              const review = node.kind === 'human_review';
              const after = i > 4;
              return (
                <li
                  key={node.kind}
                  className={cx(
                    'flex min-h-[112px] flex-col gap-2 p-4 transition-colors duration-500',
                    !visible && 'bg-canvas',
                    visible && (review ? 'bg-peri text-ink' : 'bg-ink text-canvas'),
                  )}
                >
                  <div
                    className={cx(
                      'flex flex-1 flex-col gap-2 transition-all duration-500 ease-house',
                      visible ? 'translate-y-0 opacity-100' : 'translate-y-2 opacity-0',
                      after && 'opacity-50',
                    )}
                  >
                    <span className="font-mono text-[10px] uppercase tracking-[0.14em] opacity-60">
                      /{String(i + 1).padStart(2, '0')} {node.kind}
                    </span>
                    <span className="font-display text-2xl font-normal tracking-[-0.02em]">{node.title}</span>
                    <span className="mt-auto font-mono text-xs">{node.count}</span>
                  </div>
                </li>
              );
            })}
          </ol>
          <p className="mt-auto max-w-[520px] text-[15px] leading-[1.45]">
            You write the brief. Okom picks the steps and wires them. Drag, reconnect or edit
            any of it by hand; it stays one versioned graph.
          </p>
        </div>

        {/* Written per lead */}
        <div className="flex min-h-[560px] flex-col gap-5 bg-peri p-5 sm:p-8">
          <div className="flex flex-wrap items-baseline justify-between gap-3">
            <h3 className="font-display text-3xl font-normal tracking-[-0.03em] sm:text-[36px]">written per person, at send time.</h3>
            <span className="font-mono text-[11px] uppercase tracking-[0.14em] text-ink/60">signal frame · proprietary</span>
          </div>
          <div
            className="flex flex-col gap-3.5 border-[1.5px] border-ink bg-canvas p-5"
            onMouseEnter={() => hold(true)}
            onMouseLeave={() => hold(false)}
            onFocus={() => hold(true)}
            onBlur={() => hold(false)}
          >
            <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 font-mono text-[11px] uppercase tracking-[0.14em] text-ink-subtle">
              <div className="flex items-center gap-1" role="group" aria-label="Which founder the email is written for">
                <span className="mr-1">to:</span>
                {DEMO_LEADS.map((lead, i) => {
                  const active = i === index;
                  return (
                    <button
                      key={lead.name}
                      type="button"
                      aria-pressed={active}
                      onClick={() => pick(i)}
                      className={cx(
                        'relative px-2 py-1 uppercase tracking-[0.14em] transition-colors',
                        active ? 'bg-ink text-canvas' : 'text-ink-subtle hover:text-ink',
                      )}
                    >
                      {lead.name}
                      {active && rotating && (
                        <span
                          aria-hidden="true"
                          className="absolute inset-x-0 bottom-0 h-[2px] origin-left animate-grow-x bg-canvas/60"
                          style={{ '--grow-x-ms': `${LEAD_MS}ms` } as CSSProperties}
                        />
                      )}
                    </button>
                  );
                })}
              </div>
              <span>step 1 of 3 · from: priya@</span>
            </div>
            <div
              className="overflow-hidden transition-[height] duration-300 ease-house motion-reduce:transition-none"
              style={{ height: email.height }}
            >
              <div className="grid">
                {DEMO_LEADS.map((lead, i) => (
                  <p
                    key={lead.name}
                    ref={i === index ? email.ref : undefined}
                    className={cx(
                      'col-start-1 row-start-1 self-start text-[17px] leading-[1.5]',
                      i === index ? 'animate-slide-up' : 'invisible',
                    )}
                  >
                    {lead.email.map((paragraph, p) => (
                      <Fragment key={p}>
                        {p > 0 && (
                          <>
                            <br />
                            <br />
                          </>
                        )}
                        {paragraph.map((segment, j) =>
                          typeof segment === 'string' ? (
                            <Fragment key={j}>{segment}</Fragment>
                          ) : (
                            <Mark key={j}>{segment.text}</Mark>
                          ),
                        )}
                      </Fragment>
                    ))}
                  </p>
                ))}
              </div>
            </div>
          </div>
          <ol className="grid gap-px border-[1.5px] border-ink bg-ink">
            {SIGNAL_FRAME.map((signal, i) => (
              <li key={signal.key} className="flex flex-col items-start gap-1.5 bg-canvas p-3.5">
                <span className="font-mono text-[10px] uppercase tracking-[0.14em] text-ink-subtle">
                  /{String(i + 1).padStart(2, '0')} {signal.key}
                </span>
                <span className="text-[15px] leading-[1.35]">{signal.asks}</span>
                <span className="grid text-[15px] leading-[1.5]">
                  {DEMO_LEADS.map((lead, j) => {
                    const found = foundFor(lead, signal.key);
                    return (
                      <span
                        key={lead.name}
                        className={cx('col-start-1 row-start-1', j === index ? 'animate-slide-up' : 'invisible')}
                      >
                        {found ? <Mark>{found}</Mark> : <span className="text-ink-subtle">nothing to cite · left blank</span>}
                      </span>
                    );
                  })}
                </span>
              </li>
            ))}
          </ol>
          <div className="grid gap-3 sm:grid-cols-2">
            <Note label="if nothing was found">
              The field stays blank. The email skips it. Nothing is invented about a real person.
            </Note>
            <Note label="when they reply">
              The negotiator answers the objection and proposes times, drafted from the same
              research. You approve it before it sends.
            </Note>
          </div>
          <p className="mt-auto max-w-[520px] text-[15px] leading-[1.45]">
            One brief, three founders, three different emails: a different opener, a
            different ask, and a signal left out when the research came back empty. The
            frame is ours and it runs on every lead: three answers, each with the page it
            came from, then the email is drafted against them and your brand voice at send
            time. No merge tags, no template to maintain.
          </p>
        </div>
      </div>
    </section>
  );
}

function Mark({ children }: { children: ReactNode }) {
  return <mark className="bg-lime px-1 text-ink">{children}</mark>;
}

function Note({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-1.5 bg-canvas/70 p-4">
      <span className="font-mono text-[10px] uppercase tracking-[0.14em] text-ink-subtle">{label}</span>
      <span className="text-[15px] leading-[1.4]">{children}</span>
    </div>
  );
}

/** Mono eyebrow, huge lowercase heading, an italic serif tail. */
function SectionHeading({
  eyebrow,
  title,
  italic,
  inverted = false,
}: {
  eyebrow: string;
  title: string;
  italic?: string;
  inverted?: boolean;
}) {
  return (
    <div className="relative flex flex-col gap-4">
      <span className={cx('font-mono text-xs uppercase tracking-[0.14em]', inverted ? 'text-canvas/60' : 'text-ink-subtle')}>
        {eyebrow}
      </span>
      <h2 className="font-display text-[clamp(40px,7vw,96px)] font-normal leading-[0.92] tracking-[-0.04em]">
        {title}
        {italic && (
          <>
            {' '}
            <span className={cx('serif-italic', inverted ? 'text-lime' : 'text-ink-muted')}>{italic}</span>
          </>
        )}
      </h2>
    </div>
  );
}

// ─── The swarm ───────────────────────────────────────────────────────────────

/**
 * The roster. Each agent is a job an outbound team pays a person to do, and each line
 * names the concrete thing it touches. All seven ship today; the `live` flag stays so a
 * future agent can be listed honestly before it lands.
 */
const AGENTS = [
  {
    role: 'architect',
    replaces: 'the campaign planner',
    does: 'Reads your brief and your brand profile, picks the agents, wires them into a versioned graph and sets each one’s config. Asks when the brief is ambiguous.',
    tone: 'bg-lime',
    live: true,
  },
  {
    role: 'researcher',
    replaces: 'the SDR’s first hour on every account',
    does: 'Runs the signal frame on every lead: what changed for them, what they said about the problem, what they sell. Reads the site, the funding news and the founder’s posts to answer it. Leaves a field blank rather than guess.',
    tone: 'bg-peri',
    live: true,
  },
  {
    role: 'contact finder',
    replaces: 'the data vendor',
    does: 'Finds the right person and a verified address for each company, or reports none. Never a pattern-guessed inbox.',
    tone: 'bg-peach',
    live: true,
  },
  {
    role: 'qualifier',
    replaces: 'the list review',
    does: 'Scores every lead against the brief, drops the suppression list and the duplicates, and shows you the rest. Nothing sends until you approve.',
    tone: 'bg-lime',
    live: true,
  },
  {
    role: 'writer',
    replaces: 'the copywriter and the template',
    does: 'Drafts each step for one person, at send time, from that person’s research and your brand voice. No merge tags.',
    tone: 'bg-peri',
    live: true,
  },
  {
    role: 'scheduler',
    replaces: 'outbound ops',
    does: 'Sends from your mailbox inside its daily cap, warm-up ramp and sending window. A nine-day follow-up is a timestamp on a queue.',
    tone: 'bg-peach',
    live: true,
  },
  {
    role: 'negotiator',
    replaces: 'the person chasing replies',
    does: 'Reads each reply with the lead’s whole history, answers the objection and proposes times. Anything legal, angry or about money goes to you instead, and every draft waits for your approval unless you turn that off.',
    tone: 'bg-peri',
    live: true,
  },
];

function Swarm() {
  return (
    <section id="swarm" className="relative mx-auto max-w-site px-5 py-16 sm:px-8 lg:px-[60px] lg:py-24">
      <Pixels rows={CLOUD_D} tone="lime" className="right-8 top-10 lg:right-[60px]" />
      <div className="flex flex-col gap-8 lg:flex-row lg:items-end lg:justify-between lg:gap-12">
        <SectionHeading eyebrow="02 · the swarm" title="seven agents." italic="one for every job." />
        <p className="max-w-[420px] text-lg leading-[1.5] text-ink-muted">
          Each one does a job you would otherwise do by hand, and each one shows its work:
          what it read, what it decided, what it cost you.
        </p>
      </div>
      <ol className="mt-10 border-t-[1.5px] border-ink">
        {AGENTS.map((a, i) => (
          <li
            key={a.role}
            className={cx(
              'grid gap-3 border-b-[1.5px] border-ink py-6 sm:grid-cols-[120px_1fr_2fr] sm:items-baseline sm:gap-8',
              !a.live && 'bg-ink text-canvas sm:-mx-6 sm:px-6',
            )}
          >
            <span className="flex items-center gap-3 font-mono text-sm">
              <span className={cx('inline-block h-[22px] w-[22px]', a.live ? a.tone : 'bg-lime')} aria-hidden="true" />
              {String(i + 1).padStart(2, '0')}
            </span>
            <span className="flex flex-col gap-1.5">
              <span className="font-display text-[40px] font-normal leading-none tracking-[-0.03em] sm:text-[48px]">{a.role}</span>
              <span className="font-mono text-[11px] uppercase tracking-[0.12em] text-ink-subtle">
                replaces {a.replaces}
              </span>
            </span>
            <span className={cx('max-w-[560px] text-[17px] leading-[1.5]', a.live ? 'text-ink-muted' : 'text-canvas/75')}>{a.does}</span>
          </li>
        ))}
        <li className="grid gap-3 border-b-[1.5px] border-ink bg-peri py-6 sm:-mx-6 sm:grid-cols-[120px_1fr_2fr] sm:items-baseline sm:gap-8 sm:px-6">
          <span className="flex items-center gap-3 font-mono text-sm">
            <span className="inline-block h-[22px] w-[22px] bg-ink" aria-hidden="true" />
            you
          </span>
          <span className="font-display text-[40px] font-normal leading-none tracking-[-0.03em] sm:text-[48px]">still the boss.</span>
          <span className="max-w-[560px] text-[17px] leading-[1.5] text-ink/80">
            You write the brief, you approve the list, and every agent’s decision is yours to
            overrule. Nothing goes out that you have not seen.
          </span>
        </li>
      </ol>
    </section>
  );
}

// ─── How it works ────────────────────────────────────────────────────────────

const STEPS = [
  {
    label: 'brief',
    tone: 'bg-lime',
    body: 'Who, where, what they did recently, who to skip, whose mailbox. The architect asks when it is ambiguous and otherwise gets on with it.',
  },
  {
    label: 'design',
    tone: 'bg-peri',
    body: 'A graph of typed agents you can read, drag and reconnect. The architect and you edit the same artefact. The server validates every save.',
  },
  {
    label: 'run',
    tone: 'bg-peach',
    body: 'A durable queue walks the graph. Each agent records what it found and dropped. It pauses at review until you approve.',
  },
  {
    label: 'send',
    tone: 'bg-ink',
    body: 'From your Gmail or SMTP account, inside its daily cap, warm-up ramp and sending window. Replies land in one inbox with the lead’s whole history beside them.',
  },
];

function HowItWorks() {
  return (
    <section id="how" className="relative mx-auto max-w-site px-5 py-16 sm:px-8 lg:px-[60px] lg:py-24">
      <Pixels rows={CLOUD_D} tone="peri" className="right-8 top-10 lg:right-[60px]" />
      <div className="flex flex-col gap-8 lg:flex-row lg:items-end lg:justify-between lg:gap-12">
        <SectionHeading eyebrow="03 · process" title="four steps." italic="you show up for two." />
        <p className="max-w-[420px] text-lg leading-[1.5] text-ink-muted">
          Write the brief. Approve the list. Everything in between is visible and everything
          after it is logged.
        </p>
      </div>
      <ol className="mt-10 border-t-[1.5px] border-ink">
        {STEPS.map((s, i) => (
          <li key={s.label} className="grid gap-4 border-b-[1.5px] border-ink py-7 sm:grid-cols-[120px_1fr_2fr] sm:items-baseline sm:gap-8">
            <span className="flex items-center gap-3 font-mono text-sm">
              <span className={cx('inline-block h-[22px] w-[22px]', s.tone)} aria-hidden="true" />
              {String(i + 1).padStart(2, '0')}
            </span>
            <span className="font-display text-[44px] font-normal leading-none tracking-[-0.03em] sm:text-[56px]">{s.label}</span>
            <span className="max-w-[560px] text-[17px] leading-[1.5] text-ink-muted">{s.body}</span>
          </li>
        ))}
      </ol>
    </section>
  );
}

// ─── Your agent ──────────────────────────────────────────────────────────────

/**
 * Okom is an MCP server, so a customer can run it from the agent they already use. One
 * address, three ways to add it; the rest of the page already said what the tools do.
 * The numbers are real: the tool count comes from api/mcp/tools, the log from
 * Settings › Connections.
 */
const MCP_URL = 'https://okom.ai/mcp';

const CLIENTS = [
  {
    name: 'claude.ai and claude desktop',
    how: 'Settings › Connectors › Add custom connector, paste the address, sign in to Okom once.',
    code: MCP_URL,
  },
  {
    name: 'claude code',
    how: 'One command in the terminal. Sign in when it asks, or use a token from Settings.',
    code: `claude mcp add --transport http okom ${MCP_URL}`,
  },
  {
    name: 'codex',
    how: 'One command, then codex mcp login okom.',
    code: `codex mcp add okom --url ${MCP_URL}`,
  },
];

function Agents() {
  return (
    <section id="agents" className="relative mx-auto max-w-site px-5 py-16 sm:px-8 lg:px-[60px] lg:py-24">
      <Pixels rows={CLOUD_B} tone="peach" className="right-8 top-10 lg:right-[60px]" />
      <div className="flex flex-col gap-8 lg:flex-row lg:items-end lg:justify-between lg:gap-12">
        <SectionHeading eyebrow="04 · your agent" title="run it from claude." italic="or codex, or a script." />
        <p className="max-w-[420px] text-lg leading-[1.5] text-ink-muted">
          Okom is an MCP server. Add one address to Claude, Codex or any client that speaks
          the protocol, sign in once, and it can brief the architect, read the leads, triage
          replies and, only if you allow it, send.
        </p>
      </div>
      <ol className="mt-10 grid gap-px border-[1.5px] border-ink bg-ink lg:grid-cols-3">
        {CLIENTS.map((client, i) => (
          <li key={client.name} className="flex flex-col gap-3 bg-canvas p-5">
            <span className="font-mono text-[10px] uppercase tracking-[0.14em] text-ink-subtle">
              /{String(i + 1).padStart(2, '0')} {client.name}
            </span>
            <span className="text-[15px] leading-[1.45]">{client.how}</span>
            <code className="mt-auto overflow-x-auto whitespace-nowrap border-[1.5px] border-ink bg-surface px-3 py-2 font-mono text-[12px] text-ink">
              {client.code}
            </code>
          </li>
        ))}
      </ol>
      <div className="mt-3 grid gap-3 sm:grid-cols-2">
        <Note label="what it can do">
          41 tools that call the same functions the app does: plan, estimate, run, approve the
          list, read replies. Sending sits behind its own permission, which you grant or
          withhold when you connect.
        </Note>
        <Note label="what you see">
          Every call is written to a log in Settings › Connections: which agent, which tool,
          what it cost. Disconnect it in one click; a token you made can be revoked the same
          way.
        </Note>
      </div>
    </section>
  );
}

// ─── Position ────────────────────────────────────────────────────────────────

function Position() {
  return (
    <section className="relative bg-ink py-16 text-canvas lg:py-24">
      <Pixels rows={CLOUD_B} tone="lime" className="-top-3 right-6 lg:right-[60px]" />
      <div className="mx-auto grid max-w-site gap-10 px-5 sm:px-8 lg:grid-cols-2 lg:gap-16 lg:px-[60px]">
        <SectionHeading eyebrow="05 · position" title="not sequences." italic="campaigns." inverted />
        <div className="flex flex-col gap-6 text-[17px] leading-[1.5] text-canvas/80 lg:pt-10 lg:text-[19px]">
          <p>
            A sequence tool stores your steps and leaves the work to you. Okom stores the
            whole campaign as data: who to find, how to judge them, what to write, when to
            stop. Adding a capability is a new step in the registry, not a new prompt to
            babysit.
          </p>
          <p>
            Every step shows what came in, what went out and what it cost in credits. If a
            run looks wrong, you can see exactly where.
          </p>
          <div className="mt-2 flex flex-wrap gap-2.5">
            {['versioned graph', 'postgres queue', 'your mailbox', 'metered in credits'].map((t) => (
              <span key={t} className="border border-canvas/30 px-3 py-2 font-mono text-xs uppercase tracking-[0.1em]">
                {t}
              </span>
            ))}
          </div>
        </div>
      </div>
    </section>
  );
}

// ─── Beta: pricing and access ────────────────────────────────────────────────

const VOLUMES = ['under 500', '500 to 2000', '2000 to 10000', 'over 10000'];

function Beta() {
  const [form, setForm] = useState<AccessRequest>({
    email: '',
    name: '',
    company: '',
    website: '',
    use_case: '',
    monthly_volume: '',
  });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [sent, setSent] = useState(false);

  const set = (key: keyof AccessRequest) => (event: { target: { value: string } }) =>
    setForm((f) => ({ ...f, [key]: event.target.value }));

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api.requestAccess(form);
      setSent(true);
    } catch (err) {
      setError(errorMessage(err, 'Could not send the request'));
    } finally {
      setBusy(false);
    }
  }

  const input =
    'h-12 w-full border-b-[1.5px] border-ink/30 bg-transparent px-0 text-[16px] text-ink placeholder:text-ink-subtle/70 focus:border-ink focus:outline-none';

  return (
    <section id="access" className="relative mx-auto max-w-site px-5 py-16 sm:px-8 lg:px-[60px] lg:py-24">
      <Pixels rows={CLOUD_C} tone="peach" className="right-10 top-6 lg:right-[80px]" />
      <div className="grid gap-10 lg:grid-cols-[1fr_1.1fr] lg:gap-16">
        <div className="flex flex-col gap-6">
          <SelectionLabel className="self-start !text-base sm:!text-lg lg:!text-xl">Closed beta</SelectionLabel>
          <SectionHeading eyebrow="06 · access" title="small batches," italic="read by a person." />
          <p className="max-w-[480px] text-lg leading-[1.5] text-ink-muted">
            We are letting in a few teams at a time while the send path hardens. If it is a
            fit, an invite code arrives by email. If it is not yet, we say so rather than
            leave you waiting.
          </p>
          <dl className="mt-2 grid grid-cols-3 gap-px border-[1.5px] border-ink bg-ink">
            {[
              { value: '1,000', label: 'credits on every new workspace' },
              { value: 'free', label: 'while we are in beta, no card and no plan' },
              { value: 'cap', label: 'per-campaign budget stops a run at the line' },
            ].map((s) => (
              <div key={s.label} className="flex flex-col gap-1.5 bg-canvas p-4">
                <dt className="font-display text-[28px] font-normal leading-none tracking-[-0.02em] sm:text-[34px]">{s.value}</dt>
                <dd className="text-[13px] leading-snug text-ink-muted">{s.label}</dd>
              </div>
            ))}
          </dl>
        </div>

        {sent ? (
          <div className="flex flex-col justify-center border-[1.5px] border-ink bg-canvas p-8 lg:p-10">
            <span className="flex h-10 w-10 items-center justify-center bg-lime">
              <Check size={18} strokeWidth={2.5} />
            </span>
            <h3 className="mt-6 font-display text-[36px] font-normal leading-none tracking-[-0.03em]">you are on the list.</h3>
            <p className="mt-4 text-[15px] leading-relaxed text-ink-muted">
              We read every request. Invites go out in batches, by email, to{' '}
              <span className="text-ink">{form.email}</span>. There is nothing else to do now.
              If you already have a code, sign up and enter it there.
            </p>
            <Pill to="/login?mode=signup" className="mt-8 self-start">
              I have a code
            </Pill>
          </div>
        ) : (
          <form onSubmit={submit} className="flex flex-col gap-6 border-[1.5px] border-ink bg-canvas p-6 sm:p-9" noValidate>
            <div className="grid gap-6 sm:grid-cols-2">
              <div>
                <label className="label" htmlFor="ar-name">name</label>
                <input id="ar-name" className={input} value={form.name} onChange={set('name')} autoComplete="name" placeholder="Priya Shah" />
              </div>
              <div>
                <label className="label" htmlFor="ar-email">work email</label>
                <input id="ar-email" className={input} type="email" required value={form.email} onChange={set('email')} autoComplete="email" placeholder="priya@company.com" />
              </div>
              <div>
                <label className="label" htmlFor="ar-company">company</label>
                <input id="ar-company" className={input} value={form.company} onChange={set('company')} autoComplete="organization" placeholder="Company" />
              </div>
              <div>
                <label className="label" htmlFor="ar-website">website</label>
                <input id="ar-website" className={input} value={form.website} onChange={set('website')} autoComplete="url" placeholder="company.com" />
              </div>
            </div>
            <div>
              <label className="label" htmlFor="ar-usecase">what you sell, and to whom</label>
              <textarea id="ar-usecase" className={cx(input, 'h-24 resize-y py-3')} value={form.use_case} onChange={set('use_case')} placeholder="Two or three sentences is plenty." />
            </div>
            <div>
              <span className="label">emails per month</span>
              <div className="flex flex-wrap gap-2">
                {VOLUMES.map((v) => {
                  const on = form.monthly_volume === v;
                  return (
                    <button
                      type="button"
                      key={v}
                      onClick={() => setForm((f) => ({ ...f, monthly_volume: v }))}
                      aria-pressed={on}
                      className={cx(
                        'border-[1.5px] px-3.5 py-2.5 text-sm transition-colors',
                        on ? 'border-ink bg-ink text-canvas' : 'border-ink/30 hover:border-ink',
                      )}
                    >
                      {v}
                    </button>
                  );
                })}
              </div>
            </div>
            {error && (
              <p role="alert" className="text-sm text-critical">
                {error}
              </p>
            )}
            <div className="flex flex-wrap items-center justify-between gap-4">
              <button
                type="submit"
                disabled={busy || !form.email}
                className="inline-flex items-center gap-2.5 rounded-full bg-ink px-7 py-4 text-[17px] font-medium text-canvas transition-colors hover:bg-brand-hover disabled:pointer-events-none disabled:opacity-50"
              >
                {busy ? 'Sending' : 'Request access'}
                <ArrowRight size={17} strokeWidth={2.25} className="text-lime" />
              </button>
              <span className="text-[13px] text-ink-subtle">
                Already invited?{' '}
                <Link to="/login?mode=signup" className="text-ink underline underline-offset-[3px]">
                  Create your account
                </Link>
              </span>
            </div>
          </form>
        )}
      </div>
    </section>
  );
}

// ─── Footer ──────────────────────────────────────────────────────────────────

function SiteFooter() {
  return (
    <footer className="relative border-t-[1.5px] border-ink">
      <div className="mx-auto flex max-w-site flex-col gap-4 px-5 py-8 text-sm text-ink-subtle sm:flex-row sm:items-center sm:justify-between sm:px-8 lg:px-[60px]">
        <Logo size="sm" />
        <div className="flex flex-wrap gap-6">
          <a href="https://koso.ai" target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 transition-colors hover:text-ink">
            koso.ai <ArrowUpRight size={12} />
          </a>
          <a href="mailto:hello@okom.ai" className="transition-colors hover:text-ink">
            hello@okom.ai
          </a>
          <Link to="/login" className="transition-colors hover:text-ink">
            sign in
          </Link>
        </div>
        <span className="font-mono text-[11px] uppercase tracking-[0.14em]">closed beta</span>
      </div>
    </footer>
  );
}
