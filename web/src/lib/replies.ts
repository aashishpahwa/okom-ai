/**
 * What a reply label and an escalation mean to the person reading the inbox.
 *
 * Pure so the copy is testable: every string here is shown next to a stranger's email,
 * and a wrong tone ("Interested!" on an unsubscribe) is the kind of bug nobody files.
 */
import type { ReplyLabel } from '@/lib/api';
import type { Tone } from '@/components/ui';

export const REPLY_LABELS: ReplyLabel[] = [
  'interested',
  'objection',
  'not_now',
  'wrong_person',
  'out_of_office',
  'unsubscribe',
  'bounce',
];

/** Labels a workspace may opt into sending agent drafts for without review. */
export const AUTO_SEND_LABELS: { label: ReplyLabel; title: string; description: string }[] = [
  {
    label: 'interested',
    title: 'Send replies to interested leads automatically',
    description:
      'The agent confirms interest, answers their question and offers 2 to 3 meeting times. Off means every draft waits for you in the inbox.',
  },
  {
    label: 'objection',
    title: 'Send replies to objections automatically',
    description:
      'The agent answers the objection from the brand profile and still asks for the meeting. Drafts that mention a price or term the profile does not state always wait for you.',
  },
  {
    label: 'not_now',
    title: 'Send replies to "not now" automatically',
    description:
      'One sentence accepting the timing, then the meeting times as an option for later.',
  },
];

const LABEL_TEXT: Record<ReplyLabel, string> = {
  interested: 'Interested',
  objection: 'Objection',
  not_now: 'Not now',
  wrong_person: 'Wrong person',
  out_of_office: 'Out of office',
  unsubscribe: 'Unsubscribed',
  bounce: 'Bounced',
};

const LABEL_TONE: Record<ReplyLabel, Tone> = {
  interested: 'positive',
  objection: 'caution',
  not_now: 'info',
  wrong_person: 'neutral',
  out_of_office: 'neutral',
  unsubscribe: 'critical',
  bounce: 'critical',
};

export function labelText(label: ReplyLabel | null | undefined): string {
  return label ? LABEL_TEXT[label] : 'Not classified yet';
}

export function labelTone(label: ReplyLabel | null | undefined): Tone {
  return label ? LABEL_TONE[label] : 'neutral';
}

const ESCALATION_TEXT: Record<string, string> = {
  legal: 'Mentions legal action. Answer this one yourself.',
  refund: 'Asks about a refund. Answer this one yourself.',
  anger: 'The tone is hostile. Answer this one yourself, or leave it.',
  budget: 'This campaign hit its credit budget before the agent could read the reply.',
  credits: 'The workspace ran out of credits before the agent could read the reply.',
  unmatched:
    'This reply did not match any email we sent, so there is no thread to answer from.',
};

/** Why the agent stopped, in words. '' when it did not stop. */
export function escalationText(reason: string | null | undefined): string {
  if (!reason) return '';
  return ESCALATION_TEXT[reason] ?? `Flagged for a person: ${reason}.`;
}

/**
 * What happened to this reply, in one or two plain sentences for someone who has never
 * seen an agent handle mail. Every branch says what was done and what, if anything, the
 * reader has to do now.
 */
export function describeOutcome(message: {
  reply_label: ReplyLabel | null;
  reply_escalation: string;
  draft_id: string | null;
  reply_status: string | null;
}): string {
  const label = message.reply_label;
  const named = label ? labelText(label).toLowerCase() : '';

  if (message.reply_status === 'sent') {
    return `Labeled ${named}. The agent's reply has been sent. Nothing to do unless they write back.`;
  }
  if (message.reply_status === 'pending') {
    return `Labeled ${named}. Your reply is queued and goes out in the next sending window, inside the mailbox's daily limit.`;
  }
  if (message.reply_status === 'failed') {
    return `Labeled ${named}. The reply could not be sent. Check the mailbox in Settings, then send it from your mail client.`;
  }
  if (message.draft_id) {
    return `Labeled ${named}. The agent drafted a reply below. Read it, change anything you like, then send. Nothing goes out until you do.`;
  }
  if (message.reply_escalation) {
    const why = escalationText(message.reply_escalation);
    return label
      ? `Labeled ${named}, but the agent stepped back. ${why}`
      : `The agent stepped back before labeling this. ${why}`;
  }
  switch (label) {
    case null:
      return 'Not labeled yet. The agent reads new replies within about a minute of them arriving.';
    case 'interested':
    case 'objection':
    case 'not_now':
      return `Labeled ${named}. The follow-up sequence has stopped for this lead.`;
    case 'wrong_person':
      return 'They pointed you to someone else. The follow-up sequence has stopped. Follow the pointer yourself if it is worth it.';
    case 'out_of_office':
      return 'An automatic away message. Nothing to do. The follow-up sequence continues as scheduled.';
    case 'unsubscribe':
      return 'They asked to stop. The address is on your suppression list and will never be emailed again from this workspace.';
    case 'bounce':
      return 'The email could not be delivered. The address is on your suppression list so no more mail is sent to it.';
  }
}

/** The one-line state of the agent's reply for the list row and the detail header. */
export function replyState(message: {
  reply_label: ReplyLabel | null;
  reply_escalation: string;
  draft_id: string | null;
  reply_status: string | null;
}): { text: string; tone: Tone } | null {
  if (message.reply_status === 'sent') return { text: 'Replied', tone: 'positive' };
  if (message.reply_status === 'pending') return { text: 'Reply scheduled', tone: 'live' };
  if (message.reply_status === 'failed') return { text: 'Reply failed', tone: 'critical' };
  // Both of these are stopped until a person looks, which is what periwinkle means here.
  // They were amber, which is the colour of a warning and reads as something being wrong.
  if (message.draft_id) return { text: 'Draft ready', tone: 'waiting' };
  if (message.reply_escalation) return { text: 'Needs you', tone: 'waiting' };
  return null;
}
