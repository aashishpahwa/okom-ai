/**
 * The one vocabulary for a campaign step: what a category is called, which icon stands
 * for a kind, how a step's config reads in one line, and what to call a lead.
 *
 * Shared by the canvas, the step library, the inspector and the run log, so a step
 * looks and reads the same wherever it appears. The categories are the registry's four
 * (`core/nodes/registry.py`); the icons and wording are the frontend's.
 */
import {
  AtSign,
  BrainCircuit,
  Building2,
  CopyMinus,
  FileText,
  Filter,
  FlaskConical,
  Globe,
  ListChecks,
  Radar,
  Search,
  Send,
  ShieldCheck,
  Sparkles,
  Upload,
  UserCheck,
  type LucideIcon,
} from 'lucide-react';
import type { BlueprintNode, Lead } from './api';

export const CATEGORY_ORDER = ['source', 'enrich', 'decide', 'act'] as const;
export type Category = (typeof CATEGORY_ORDER)[number];

export const CATEGORY_META: Record<Category, { label: string; blurb: string; icon: LucideIcon }> = {
  source: { label: 'Source', blurb: 'Where leads come from', icon: Radar },
  enrich: { label: 'Enrich', blurb: 'Learn more about each lead', icon: FlaskConical },
  decide: { label: 'Decide', blurb: 'Keep, drop or pause for review', icon: Filter },
  act: { label: 'Act', blurb: 'Do something with what is left', icon: Send },
};

/** Icons for the kinds people meet most; anything else falls back to its category. */
const KIND_ICONS: Record<string, LucideIcon> = {
  seed_input: ListChecks,
  csv_import: Upload,
  serp_discovery: Search,
  exa_discovery: Search,
  company_discovery: Building2,
  resolve_company_domains: Globe,
  operating_company_gate: Filter,
  scrape_page: FileText,
  research_entity: Sparkles,
  extract_organisations: Building2,
  find_contact: AtSign,
  find_decision_makers: UserCheck,
  verify_email: ShieldCheck,
  filter_rules: Filter,
  dedupe: CopyMinus,
  llm_qualify: BrainCircuit,
  human_review: UserCheck,
  enroll_sequence: Send,
};

export function iconFor(kind: string, category: string): LucideIcon {
  return KIND_ICONS[kind] ?? CATEGORY_META[(category as Category) || 'enrich']?.icon ?? Sparkles;
}

export function categoryLabel(category: string): string {
  return CATEGORY_META[category as Category]?.label ?? 'Step';
}

/** A one-line description of what this step is configured to do. */
export function summarise(kind: string, config: Record<string, unknown>): string {
  const queries = config.queries as string[] | undefined;
  const values = config.values as string[] | undefined;
  const fields = config.fields as { key: string }[] | undefined;
  const steps = config.steps as { label: string }[] | undefined;
  const rules = config.rules as { field: string }[] | undefined;
  const adapters = config.adapters as string[] | undefined;

  if (kind === 'serp_discovery' && queries?.length) {
    return queries.length === 1 ? queries[0] : `${queries.length} searches`;
  }
  if (kind === 'seed_input' && values?.length) {
    return values.length === 1 ? values[0] : `${values.length} values`;
  }
  if (kind === 'exa_discovery') return String(config.query || '');
  if (kind === 'company_discovery') {
    const target = Number(config.target_count || 0);
    const sources = adapters?.length ? `${adapters.length} source${adapters.length > 1 ? 's' : ''}` : '';
    return [target ? `${target} companies` : '', sources].filter(Boolean).join(' from ');
  }
  if (kind === 'research_entity' && fields?.length) {
    return fields.map((f) => f.key.replace(/_/g, ' ')).join(', ');
  }
  if (kind === 'enroll_sequence' && steps?.length) {
    return `${steps.length} email${steps.length > 1 ? 's' : ''}`;
  }
  if (kind === 'filter_rules' && rules?.length) {
    return `by ${rules.map((r) => r.field).join(', ')}`;
  }
  if (kind === 'llm_qualify') return String(config.criteria || '');
  if (kind === 'human_review') return String(config.title || 'You choose which to keep');
  if (kind === 'dedupe') return `by ${String(config.field || 'domain')}`;
  return '';
}

/**
 * What to call a lead on screen.
 *
 * Discovery writes company candidates with a company name and no domain yet; the
 * homepage step fills the domain in later. A lookup that treated an empty string as an
 * answer rendered forty blank rows, which read as "the companies are missing".
 */
export function leadLabel(lead: Lead): { primary: string; secondary: string } {
  const data = (lead.data ?? {}) as Record<string, unknown>;
  const text = (key: string) => {
    const value = data[key];
    return typeof value === 'string' ? value.trim() : '';
  };
  const name =
    text('organisation_name') || text('company_name') || text('company') || text('name');
  const domain = text('domain') || hostOf(text('url')) || hostOf(text('homepage_hint'));
  const primary = name || domain || text('title') || lead.email || bareKey(lead.external_key);
  const secondary = [
    name && domain ? domain : '',
    text('title') && !name ? '' : text('title'),
    text('company_evidence') || text('snippet'),
  ]
    .filter(Boolean)
    .find(Boolean) ?? '';
  return { primary, secondary: secondary === primary ? '' : secondary };
}

/*
  Why a step dropped a lead. A node that lets a lead go records the reason as it decides
  (`core/nodes/drops.py`), and the API hands it back on the lead as `drop_label`, in
  words, with the step's own sentence in `drop_detail`. That is the answer whenever it is
  present. Leads from runs before that existed fall back to the verdict fields the steps
  used to write on the lead; the first one present is the one that acted, and a model's
  sentence is shortened to a label so it can be counted.
*/
const REASON_FIELDS = [
  'company_gate_reason',
  'resolution_reason',
  'fit_reason',
  'rejection_reason',
  'email_verification_reason',
] as const;

const REASON_WORDS: Record<string, string> = {
  target_already_met: 'target already met',
  duplicate_domain: 'same company twice',
  buyer_fit_rejected: 'not a buyer for this brief',
  unsupported_identity_evidence: 'could not confirm who they are',
  homepage_fetch_failed: 'homepage could not be read',
  homepage_fetch_blocked: 'homepage blocked the reader',
  homepage_unreadable: 'homepage had no text',
  source_platform_not_company: 'a listing, not a company',
  redirect_to_noncompany: 'redirected to a listing',
  classifier_failed: 'classifier failed',
  unresolved: 'no homepage found',
  insufficient_evidence: 'not enough evidence',
  no_usable_email: 'no email found',
  unverified_email: 'email not verified',
  failed_verification: 'email failed verification',
};

export function dropReason(lead: Lead): string {
  if (lead.drop_label) return lead.drop_label;
  const data = (lead.data ?? {}) as Record<string, unknown>;
  for (const key of REASON_FIELDS) {
    const value = data[key];
    if (typeof value !== 'string' || !value.trim()) continue;
    const raw = value.trim();
    if (REASON_WORDS[raw]) return REASON_WORDS[raw];
    if (/^[a-z0-9_]+$/.test(raw)) return raw.replace(/_/g, ' ');
    // A sentence from the model: its first clause is the label.
    const clause = raw.split(/[.;:]\s|\s[-–]\s/)[0].trim();
    return clause.length > 56 ? `${clause.slice(0, 55)}…` : clause;
  }
  return 'no reason recorded';
}

/** The step's own sentence about a drop, when it left one: "scored 32 of 40. Sells..." */
export function dropDetail(lead: Lead): string {
  return (lead.drop_detail ?? '').trim();
}

/** Reasons with counts, most common first. */
export function reasonCounts(leads: Lead[]): { reason: string; count: number }[] {
  const counts = new Map<string, number>();
  for (const lead of leads) {
    const reason = dropReason(lead);
    counts.set(reason, (counts.get(reason) ?? 0) + 1);
  }
  return [...counts.entries()]
    .map(([reason, count]) => ({ reason, count }))
    .sort((a, b) => b.count - a.count || a.reason.localeCompare(b.reason));
}

function hostOf(url: string): string {
  if (!url) return '';
  try {
    return new URL(url.includes('://') ? url : `https://${url}`).hostname.replace(/^www\./, '');
  } catch {
    return '';
  }
}

function bareKey(key: string | undefined): string {
  if (!key) return 'lead';
  const index = key.indexOf(':');
  return index === -1 ? key : key.slice(index + 1);
}

/**
 * Reading order for a graph: by row, then left to right. Gives each step the ordinal
 * people use to talk about it ("step 4 dropped everything").
 */
export function ordinals(nodes: BlueprintNode[]): Record<string, number> {
  const sorted = [...nodes].sort((a, b) => {
    const dy = (a.position?.y ?? 0) - (b.position?.y ?? 0);
    return dy !== 0 ? dy : (a.position?.x ?? 0) - (b.position?.x ?? 0);
  });
  return Object.fromEntries(sorted.map((node, index) => [node.id, index + 1]));
}
