/**
 * A form generated from a node's JSON Schema.
 *
 * The registry ships `config_schema` for every node kind precisely so this is possible.
 * Hand-writing a form per node would mean a server-side capability could not be configured
 * until someone shipped matching UI — and there are thirteen kinds today with more coming.
 *
 * Covers the shapes the registry actually uses: strings (single and multi-line), enums,
 * integers with min/max, booleans, string arrays, and arrays of objects (sequence steps,
 * filter rules, research fields). Anything else falls back to a JSON textarea rather than
 * silently refusing to render a field the user needs.
 */
import { Plus, Trash2 } from 'lucide-react';
import type { NodeKind } from '@/lib/api';
import { labelFor } from '@/lib/graphEdit';
import { Field, IconButton, Select, cx } from '@/components/ui';

type Schema = {
  type?: string;
  description?: string;
  enum?: string[];
  default?: unknown;
  minimum?: number;
  maximum?: number;
  items?: Schema;
  properties?: Record<string, Schema>;
  required?: string[];
};

export function NodeConfigForm({
  kind,
  config,
  onChange,
}: {
  kind: NodeKind;
  config: Record<string, unknown>;
  onChange: (config: Record<string, unknown>) => void;
}) {
  const schema = (kind.config_schema ?? {}) as Schema;
  const properties = schema.properties ?? {};
  const required = new Set(schema.required ?? []);

  function set(key: string, value: unknown) {
    onChange({ ...config, [key]: value });
  }

  const entries = Object.entries(properties);
  if (entries.length === 0) {
    return <p className="text-xs text-ink-subtle">This step has nothing to configure.</p>;
  }

  return (
    <div className="space-y-4">
      {entries.map(([key, property]) => (
        <SchemaField
          key={key}
          name={key}
          schema={property}
          required={required.has(key)}
          value={config[key]}
          onChange={(value) => set(key, value)}
        />
      ))}
    </div>
  );
}

function SchemaField({
  name,
  schema,
  value,
  required,
  onChange,
}: {
  name: string;
  schema: Schema;
  value: unknown;
  required: boolean;
  onChange: (value: unknown) => void;
}) {
  const label = labelFor(name);
  const missing = required && isEmpty(value);

  // ── Enum ──
  if (schema.enum?.length) {
    return (
      <Field label={label} hint={schema.description} required={required}>
        <Select
          value={String(value ?? schema.default ?? schema.enum[0])}
          aria-label={label}
          onChange={onChange}
          options={schema.enum.map((option) => ({ value: option, label: labelFor(option) }))}
        />
      </Field>
    );
  }

  // ── Boolean ──
  if (schema.type === 'boolean') {
    return (
      <label className="flex cursor-pointer items-start gap-2.5">
        <input
          type="checkbox"
          checked={Boolean(value ?? schema.default ?? false)}
          onChange={(event) => onChange(event.target.checked)}
          className="mt-0.5 accent-[var(--brand)]"
        />
        <span className="min-w-0">
          <span className="block text-sm text-ink">{label}</span>
          {schema.description && (
            <span className="block text-xs text-ink-subtle">{schema.description}</span>
          )}
        </span>
      </label>
    );
  }

  // ── Number ──
  if (schema.type === 'integer' || schema.type === 'number') {
    return (
      <Field
        label={label}
        required={required}
        error={missing ? 'Required.' : null}
        hint={
          schema.description ??
          (schema.minimum !== undefined && schema.maximum !== undefined
            ? `Between ${schema.minimum} and ${schema.maximum}.`
            : undefined)
        }
      >
        <input
          type="number"
          className="input"
          min={schema.minimum}
          max={schema.maximum}
          value={value === undefined || value === null ? '' : String(value)}
          onChange={(event) =>
            // An empty box means "unset", not zero — otherwise clearing the field to type
            // a new number silently writes 0 and the node runs with it.
            onChange(event.target.value === '' ? undefined : Number(event.target.value))
          }
        />
      </Field>
    );
  }

  // ── Array of strings ──
  if (schema.type === 'array' && (!schema.items?.type || schema.items.type === 'string')) {
    return (
      <StringList
        label={label}
        hint={schema.description}
        required={required}
        values={Array.isArray(value) ? (value as string[]) : []}
        onChange={onChange}
      />
    );
  }

  // ── Array of objects ──
  if (schema.type === 'array' && schema.items?.type === 'object') {
    return (
      <ObjectList
        label={label}
        hint={schema.description}
        required={required}
        itemSchema={schema.items}
        values={Array.isArray(value) ? (value as Record<string, unknown>[]) : []}
        onChange={onChange}
      />
    );
  }

  // ── String ──
  if (schema.type === 'string' || schema.type === undefined) {
    // Anything that reads like prose gets a textarea. A one-line input for an LLM
    // instruction hides all but the first eight words of it.
    const long = /prompt|criteria|instruction|description|query|summary|notes|title/i.test(name);
    return (
      <Field label={label} hint={schema.description} required={required} error={missing ? 'Required.' : null}>
        {long ? (
          <textarea
            className="input min-h-[76px] resize-y"
            value={String(value ?? '')}
            onChange={(event) => onChange(event.target.value)}
          />
        ) : (
          <input
            className="input"
            value={String(value ?? '')}
            onChange={(event) => onChange(event.target.value)}
          />
        )}
      </Field>
    );
  }

  // ── Anything the registry grows later ──
  return (
    <Field
      label={label}
      required={required}
      hint={`${schema.description ?? ''} Edited as JSON.`.trim()}
    >
      <textarea
        className="input min-h-[76px] resize-y font-mono text-xs"
        value={value === undefined ? '' : JSON.stringify(value, null, 2)}
        onChange={(event) => {
          try {
            onChange(event.target.value ? JSON.parse(event.target.value) : undefined);
          } catch {
            /* mid-edit JSON is usually invalid; the last valid value stands */
          }
        }}
      />
    </Field>
  );
}

function StringList({
  label,
  hint,
  values,
  required,
  onChange,
}: {
  label: string;
  hint?: string;
  values: string[];
  required: boolean;
  onChange: (values: string[]) => void;
}) {
  return (
    <Field
      label={label}
      hint={hint}
      required={required}
      error={required && values.length === 0 ? 'Add at least one.' : null}
    >
      <div className="space-y-1.5">
        {values.map((entry, index) => (
          <div key={index} className="flex gap-1.5">
            <input
              className="input"
              value={entry}
              aria-label={`${label} ${index + 1}`}
              onChange={(event) =>
                onChange(values.map((v, i) => (i === index ? event.target.value : v)))
              }
            />
            <IconButton
              label={`Remove ${label} ${index + 1}`}
              size="sm"
              icon={<Trash2 size={13} />}
              onClick={() => onChange(values.filter((_, i) => i !== index))}
            />
          </div>
        ))}
        <button
          type="button"
          onClick={() => onChange([...values, ''])}
          className="flex w-full items-center justify-center gap-1.5 rounded-lg border border-dashed border-line py-1.5 text-xs text-ink-subtle transition-colors hover:border-line-strong hover:text-ink"
        >
          <Plus size={13} /> Add
        </button>
      </div>
    </Field>
  );
}

/**
 * Repeating groups: sequence steps, filter rules, research fields.
 *
 * Each row is the item schema rendered recursively, so a sequence step gets its own label,
 * delay and prompt fields rather than a blob of JSON.
 */
function ObjectList({
  label,
  hint,
  itemSchema,
  values,
  required,
  onChange,
}: {
  label: string;
  hint?: string;
  itemSchema: Schema;
  values: Record<string, unknown>[];
  required: boolean;
  onChange: (values: Record<string, unknown>[]) => void;
}) {
  const properties = itemSchema.properties ?? {};
  const itemRequired = new Set(itemSchema.required ?? []);

  function blank(): Record<string, unknown> {
    const next: Record<string, unknown> = {};
    for (const [key, property] of Object.entries(properties)) {
      if (property.default !== undefined) next[key] = property.default;
    }
    return next;
  }

  return (
    <Field
      label={label}
      hint={hint}
      required={required}
      error={required && values.length === 0 ? 'Add at least one.' : null}
    >
      <div className="space-y-2">
        {values.map((item, index) => (
          <div key={index} className={cx('rounded-lg border border-line bg-surface-sunken p-3')}>
            <div className="mb-2 flex items-center justify-between">
              <span className="text-2xs font-medium uppercase tracking-wide text-ink-subtle">
                {label} {index + 1}
              </span>
              <IconButton
                label={`Remove ${label} ${index + 1}`}
                size="sm"
                icon={<Trash2 size={13} />}
                onClick={() => onChange(values.filter((_, i) => i !== index))}
              />
            </div>
            <div className="space-y-3">
              {Object.entries(properties).map(([key, property]) => (
                <SchemaField
                  key={key}
                  name={key}
                  schema={property}
                  required={itemRequired.has(key)}
                  value={item[key]}
                  onChange={(value) =>
                    onChange(
                      values.map((v, i) => (i === index ? { ...v, [key]: value } : v)),
                    )
                  }
                />
              ))}
            </div>
          </div>
        ))}
        <button
          type="button"
          onClick={() => onChange([...values, blank()])}
          className="flex w-full items-center justify-center gap-1.5 rounded-lg border border-dashed border-line py-2 text-xs text-ink-subtle transition-colors hover:border-line-strong hover:text-ink"
        >
          <Plus size={13} /> Add {label.toLowerCase().replace(/s$/, '')}
        </button>
      </div>
    </Field>
  );
}

function isEmpty(value: unknown): boolean {
  return (
    value === undefined ||
    value === null ||
    value === '' ||
    (Array.isArray(value) && value.length === 0)
  );
}
