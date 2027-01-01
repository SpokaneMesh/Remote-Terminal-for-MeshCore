import { useCallback, useEffect, useMemo, useState } from 'react';
import { Plus, Trash2 } from 'lucide-react';
import { Input } from '../ui/input';
import { Label } from '../ui/label';
import { Button } from '../ui/button';
import { Checkbox } from '../ui/checkbox';
import { Separator } from '../ui/separator';
import { toast } from '../ui/sonner';
import { api } from '../../api';
import type {
  BroadcastTelemetryConfig,
  BroadcastTelemetryFeedConfig,
  BroadcastTelemetryFeedKind,
} from '../../types';

/** Public CoreScope of the Inland NW Mesh: has the telemetry API. */
export const PUBLIC_CORESCOPE_FEED: BroadcastTelemetryFeedConfig = {
  label: 'inwmesh',
  url: 'https://scope.inwmesh.org',
  kind: 'api',
  enabled: true,
};

const LABEL_RE = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,31}$/;
const MAX_FEEDS = 10;

type NumberField =
  | 'poll_hours'
  | 'backfill_days'
  | 'keep_days'
  | 'battery_low_v'
  | 'battery_critical_v'
  | 'stale_days';

const NUMBER_LIMITS: Record<NumberField, [number, number, boolean]> = {
  // [min, max, integer]
  poll_hours: [3, 168, true],
  backfill_days: [1, 365, true],
  keep_days: [7, 3650, true],
  battery_low_v: [2.5, 5, false],
  battery_critical_v: [2.5, 5, false],
  stale_days: [1, 90, true],
};

type Draft = { feeds: BroadcastTelemetryFeedConfig[]; channels: string[] } & Record<
  NumberField,
  string
>;

export const DEFAULT_TELEMETRY_CHANNEL = '#inwm-telemetry';
const HASHTAG_RE = /^#[A-Za-z0-9][A-Za-z0-9_-]{0,30}$/;
const SECRET_RE = /^[0-9a-fA-F]{32}$/;
const MAX_CHANNELS = 5;

function toDraft(config: BroadcastTelemetryConfig): Draft {
  return {
    feeds: config.feeds.map((f) => ({ ...f })),
    channels: [...(config.channels ?? [])],
    poll_hours: String(config.poll_hours),
    backfill_days: String(config.backfill_days),
    keep_days: String(config.keep_days),
    battery_low_v: config.battery_low_v.toFixed(2),
    battery_critical_v: config.battery_critical_v.toFixed(2),
    stale_days: String(config.stale_days),
  };
}

/** Check a draft; returns the config to save, or the problems found. */
export function validateDraft(
  draft: Draft
): { config: BroadcastTelemetryConfig; errors: [] } | { config: null; errors: string[] } {
  const errors: string[] = [];
  const numbers = {} as Record<NumberField, number>;
  for (const [key, [min, max, integer]] of Object.entries(NUMBER_LIMITS) as [
    NumberField,
    [number, number, boolean],
  ][]) {
    const value = Number(draft[key]);
    if (draft[key].trim() === '' || !Number.isFinite(value) || value < min || value > max) {
      errors.push(`${FIELD_NAMES[key]} must be between ${min} and ${max}.`);
    } else if (integer && !Number.isInteger(value)) {
      errors.push(`${FIELD_NAMES[key]} must be a whole number.`);
    }
    numbers[key] = value;
  }
  if (numbers.battery_critical_v >= numbers.battery_low_v) {
    errors.push('The red (critical) battery mark must be below the yellow (low) mark.');
  }
  const seen = new Set<string>();
  const feeds = draft.feeds.map((f) => ({ ...f, label: f.label.trim(), url: f.url.trim() }));
  feeds.forEach((f, i) => {
    const which = f.label || `Feed ${i + 1}`;
    if (!LABEL_RE.test(f.label)) {
      errors.push(`${which}: the name can use letters, digits, dot, dash and underscore (max 32).`);
    } else if (seen.has(f.label.toLowerCase())) {
      errors.push(`${which}: two feeds have this name.`);
    }
    seen.add(f.label.toLowerCase());
    if (!/^https?:\/\/[^\s/?#@]+/i.test(f.url)) {
      errors.push(`${which}: the address must start with http:// or https://`);
    }
  });
  const channels: string[] = [];
  draft.channels.forEach((raw) => {
    const value = raw.trim().toLowerCase();
    if (!value) return;
    if (!HASHTAG_RE.test(value) && !SECRET_RE.test(value)) {
      errors.push(`Channel "${raw.trim()}": use #name or a 32-digit hex secret.`);
    } else if (channels.includes(value)) {
      errors.push(`Channel ${value} is listed twice.`);
    } else {
      channels.push(value);
    }
  });
  if (errors.length) return { config: null, errors };
  return {
    config: {
      feeds: feeds.map((f) => ({ ...f, url: f.url.replace(/\/+$/, '') })),
      channels,
      ...numbers,
    },
    errors: [],
  };
}

const FIELD_NAMES: Record<NumberField, string> = {
  poll_hours: 'Check feeds every (hours)',
  backfill_days: 'First fetch goes back (days)',
  keep_days: 'Keep history for (days)',
  battery_low_v: 'Yellow below (V)',
  battery_critical_v: 'Red below (V)',
  stale_days: 'Grey out after (days)',
};

const KIND_HELP: Record<BroadcastTelemetryFeedKind, string> = {
  api: 'Decoded readings, including telemetry sent on a channel. Use this when the CoreScope has it.',
  packets: 'Raw telemetry packets only. For a CoreScope without the telemetry API.',
};

function NumberInput({
  field,
  draft,
  onChange,
  step,
}: {
  field: NumberField;
  draft: Draft;
  onChange: (field: NumberField, value: string) => void;
  step?: string;
}) {
  const [min, max] = NUMBER_LIMITS[field];
  return (
    <div className="space-y-1">
      <Label htmlFor={`telemetry-${field}`}>{FIELD_NAMES[field]}</Label>
      <Input
        id={`telemetry-${field}`}
        type="number"
        inputMode="decimal"
        min={min}
        max={max}
        step={step ?? '1'}
        value={draft[field]}
        onChange={(e) => onChange(field, e.target.value)}
        className="w-32"
      />
    </div>
  );
}

export function SettingsTelemetrySection({ className }: { className?: string }) {
  const [saved, setSaved] = useState<BroadcastTelemetryConfig | null>(null);
  const [fromSettings, setFromSettings] = useState(false);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [tests, setTests] = useState<Record<number, { ok: boolean; detail: string } | 'running'>>(
    {}
  );

  const load = useCallback(async () => {
    try {
      const res = await api.broadcastTelemetrySettings();
      setSaved(res.config);
      setFromSettings(res.saved);
      setDraft(toDraft(res.config));
      setTests({});
      setLoadError(null);
    } catch (e) {
      setLoadError(e instanceof Error ? e.message : String(e));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const checked = useMemo(() => (draft ? validateDraft(draft) : null), [draft]);
  const dirty = useMemo(
    () => !!draft && !!saved && JSON.stringify(draft) !== JSON.stringify(toDraft(saved)),
    [draft, saved]
  );

  if (loadError) {
    return (
      <div className={className}>
        <p className="text-sm text-destructive">
          Could not load the telemetry settings: {loadError}
        </p>
        <Button variant="outline" size="sm" className="mt-2" onClick={() => void load()}>
          Try again
        </Button>
      </div>
    );
  }
  if (!draft || !saved) {
    return (
      <div className={className}>
        <p className="text-sm text-muted-foreground">Loading telemetry settings...</p>
      </div>
    );
  }

  const setNumber = (field: NumberField, value: string) => setDraft({ ...draft, [field]: value });
  const setFeed = (index: number, patch: Partial<BroadcastTelemetryFeedConfig>) => {
    setDraft({
      ...draft,
      feeds: draft.feeds.map((f, i) => (i === index ? { ...f, ...patch } : f)),
    });
    setTests((t) => {
      const next = { ...t };
      delete next[index];
      return next;
    });
  };
  const removeFeed = (index: number) => {
    setDraft({ ...draft, feeds: draft.feeds.filter((_, i) => i !== index) });
    setTests({});
  };
  const addFeed = (feed: BroadcastTelemetryFeedConfig) =>
    setDraft({ ...draft, feeds: [...draft.feeds, { ...feed }] });
  const hasPublic = draft.feeds.some(
    (f) => f.url.trim().replace(/\/+$/, '').toLowerCase() === PUBLIC_CORESCOPE_FEED.url
  );

  const testFeed = async (index: number) => {
    const feed = draft.feeds[index];
    setTests((t) => ({ ...t, [index]: 'running' }));
    try {
      const res = await api.testBroadcastTelemetryFeed(feed.url.trim(), feed.kind);
      setTests((t) => ({ ...t, [index]: res }));
    } catch (e) {
      setTests((t) => ({
        ...t,
        [index]: { ok: false, detail: e instanceof Error ? e.message : String(e) },
      }));
    }
  };

  const save = async () => {
    if (!checked?.config) return;
    setBusy(true);
    try {
      const res = await api.saveBroadcastTelemetrySettings(checked.config);
      setSaved(res.config);
      setFromSettings(res.saved);
      setDraft(toDraft(res.config));
      toast.success('Repeater Telemetry settings saved', {
        description: 'Feeds are checked again now.',
      });
    } catch (e) {
      toast.error('Could not save', { description: e instanceof Error ? e.message : String(e) });
    } finally {
      setBusy(false);
    }
  };

  const reset = async () => {
    if (
      !window.confirm(
        "Forget these settings and use the server's defaults (its MESHCORE_TELEMETRY_* environment variables) again?"
      )
    )
      return;
    setBusy(true);
    try {
      const res = await api.resetBroadcastTelemetrySettings();
      setSaved(res.config);
      setFromSettings(res.saved);
      setDraft(toDraft(res.config));
      setTests({});
      toast.success("Back to the server's defaults");
    } catch (e) {
      toast.error('Could not reset', { description: e instanceof Error ? e.message : String(e) });
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className={className}>
      <div className="space-y-1">
        <p className="text-sm text-muted-foreground">
          Where this RemoteTerm gets repeater telemetry, how long it keeps it and how the Repeater
          Telemetry list colours batteries. These settings apply to everyone using this RemoteTerm.
        </p>
        {!fromSettings && (
          <p className="text-[0.8125rem] text-muted-foreground" data-testid="telemetry-env-note">
            Now using the server&apos;s defaults (MESHCORE_TELEMETRY_* environment variables). Once
            you save here, these settings are used instead.
          </p>
        )}
      </div>

      <Separator className="my-4" />

      <div className="space-y-3">
        <div>
          <h3 className="text-base font-semibold tracking-tight">CoreScope feeds</h3>
          <p className="text-[0.8125rem] text-muted-foreground">
            A CoreScope adds what this radio can't hear: repeaters out of its range and telemetry
            sent straight to one observer. Without a feed, only telemetry this radio hears is shown.
          </p>
        </div>

        {draft.feeds.length === 0 && (
          <p className="text-sm italic text-muted-foreground">No feeds.</p>
        )}

        {draft.feeds.map((feed, i) => {
          const test = tests[i];
          return (
            <div
              key={i}
              className="space-y-2 rounded-md border border-border/60 p-3"
              data-testid="telemetry-feed"
            >
              <div className="flex flex-wrap items-end gap-2">
                <div className="space-y-1">
                  <Label htmlFor={`feed-label-${i}`}>Name</Label>
                  <Input
                    id={`feed-label-${i}`}
                    value={feed.label}
                    onChange={(e) => setFeed(i, { label: e.target.value })}
                    className="w-32"
                    maxLength={32}
                  />
                </div>
                <div className="min-w-[14rem] flex-1 space-y-1">
                  <Label htmlFor={`feed-url-${i}`}>Address</Label>
                  <Input
                    id={`feed-url-${i}`}
                    value={feed.url}
                    placeholder="https://scope.example.org"
                    onChange={(e) => setFeed(i, { url: e.target.value })}
                  />
                </div>
                <div className="space-y-1">
                  <Label htmlFor={`feed-kind-${i}`}>Type</Label>
                  <select
                    id={`feed-kind-${i}`}
                    value={feed.kind}
                    onChange={(e) =>
                      setFeed(i, { kind: e.target.value as BroadcastTelemetryFeedKind })
                    }
                    className="block h-9 rounded-md border border-input bg-background px-2 text-sm"
                  >
                    <option value="api">Telemetry API</option>
                    <option value="packets">Raw packets</option>
                  </select>
                </div>
              </div>
              <p className="text-xs text-muted-foreground">{KIND_HELP[feed.kind]}</p>
              <div className="flex flex-wrap items-center gap-3">
                <div className="flex items-center gap-2">
                  <Checkbox
                    id={`feed-enabled-${i}`}
                    checked={feed.enabled}
                    onCheckedChange={(c) => setFeed(i, { enabled: c === true })}
                  />
                  <Label htmlFor={`feed-enabled-${i}`}>On</Label>
                </div>
                <Button
                  variant="outline"
                  size="sm"
                  disabled={test === 'running' || !feed.url.trim()}
                  onClick={() => void testFeed(i)}
                >
                  {test === 'running' ? 'Testing...' : 'Test'}
                </Button>
                <Button
                  variant="ghost"
                  size="sm"
                  aria-label={`Remove feed ${feed.label || i + 1}`}
                  onClick={() => removeFeed(i)}
                >
                  <Trash2 className="mr-1 h-4 w-4" /> Remove
                </Button>
                {test && test !== 'running' && (
                  <span
                    className={test.ok ? 'text-xs text-success' : 'text-xs text-destructive'}
                    role="status"
                    data-testid="feed-test-result"
                  >
                    {test.ok ? '✓ ' : '✗ '}
                    {test.detail}
                  </span>
                )}
              </div>
            </div>
          );
        })}

        <div className="flex flex-wrap gap-2">
          <Button
            variant="outline"
            size="sm"
            disabled={draft.feeds.length >= MAX_FEEDS}
            onClick={() => addFeed({ label: '', url: '', kind: 'api', enabled: true })}
          >
            <Plus className="mr-1 h-4 w-4" /> Add feed
          </Button>
          {!hasPublic && (
            <Button
              variant="outline"
              size="sm"
              disabled={draft.feeds.length >= MAX_FEEDS}
              onClick={() => addFeed(PUBLIC_CORESCOPE_FEED)}
            >
              <Plus className="mr-1 h-4 w-4" /> Add Inland NW Mesh CoreScope
            </Button>
          )}
        </div>
      </div>

      <Separator className="my-4" />

      <div className="space-y-3">
        <div>
          <h3 className="text-base font-semibold tracking-tight">Telemetry channels</h3>
          <p className="text-[0.8125rem] text-muted-foreground">
            Repeaters running our firmware send telemetry on a channel, by default{' '}
            <code>{DEFAULT_TELEMETRY_CHANNEL}</code>. This radio decodes what it hears on the
            channels listed here, no CoreScope needed. Use <code>#name</code> for a public channel
            or the 32-digit hex secret of a private one (set on the repeater with{' '}
            <code>set telemetry.channel</code>). The channels don&apos;t need to be added to the
            radio.
          </p>
        </div>
        {draft.channels.length === 0 && (
          <p className="text-sm italic text-muted-foreground">
            None: telemetry sent on a channel is ignored.
          </p>
        )}
        {draft.channels.map((ch, i) => (
          <div key={i} className="flex items-center gap-2" data-testid="telemetry-channel">
            <Input
              aria-label={`Telemetry channel ${i + 1}`}
              value={ch}
              placeholder="#inwm-telemetry"
              onChange={(e) =>
                setDraft({
                  ...draft,
                  channels: draft.channels.map((c, j) => (j === i ? e.target.value : c)),
                })
              }
              className="max-w-xs font-mono"
              type={SECRET_RE.test(ch.trim()) ? 'password' : 'text'}
              autoComplete="off"
              spellCheck={false}
            />
            <Button
              variant="ghost"
              size="sm"
              aria-label={`Remove channel ${ch || i + 1}`}
              onClick={() =>
                setDraft({ ...draft, channels: draft.channels.filter((_, j) => j !== i) })
              }
            >
              <Trash2 className="h-4 w-4" />
            </Button>
          </div>
        ))}
        <div className="flex flex-wrap gap-2">
          <Button
            variant="outline"
            size="sm"
            disabled={draft.channels.length >= MAX_CHANNELS}
            onClick={() => setDraft({ ...draft, channels: [...draft.channels, ''] })}
          >
            <Plus className="mr-1 h-4 w-4" /> Add channel
          </Button>
          {!draft.channels.some((c) => c.trim().toLowerCase() === DEFAULT_TELEMETRY_CHANNEL) && (
            <Button
              variant="outline"
              size="sm"
              disabled={draft.channels.length >= MAX_CHANNELS}
              onClick={() =>
                setDraft({ ...draft, channels: [...draft.channels, DEFAULT_TELEMETRY_CHANNEL] })
              }
            >
              <Plus className="mr-1 h-4 w-4" /> Add {DEFAULT_TELEMETRY_CHANNEL}
            </Button>
          )}
        </div>
      </div>

      <Separator className="my-4" />

      <div className="space-y-3">
        <h3 className="text-base font-semibold tracking-tight">Checking and history</h3>
        <div className="flex flex-wrap gap-4">
          <NumberInput field="poll_hours" draft={draft} onChange={setNumber} />
          <NumberInput field="backfill_days" draft={draft} onChange={setNumber} />
          <NumberInput field="keep_days" draft={draft} onChange={setNumber} />
        </div>
        <p className="text-xs text-muted-foreground">
          Feeds are checked every few hours to go easy on CoreScope (3 hours at most often); the
          refresh button on the Repeater Telemetry page checks now, at most every 10 minutes.
          &quot;First fetch&quot; applies when a feed or channel is new. Older readings are deleted
          after the history period.
        </p>
      </div>

      <Separator className="my-4" />

      <div className="space-y-3">
        <h3 className="text-base font-semibold tracking-tight">List colours</h3>
        <div className="flex flex-wrap gap-4">
          <NumberInput field="battery_low_v" draft={draft} onChange={setNumber} step="0.05" />
          <NumberInput field="battery_critical_v" draft={draft} onChange={setNumber} step="0.05" />
          <NumberInput field="stale_days" draft={draft} onChange={setNumber} />
        </div>
        <p className="text-xs text-muted-foreground">
          A repeater&apos;s row turns yellow or red by its latest battery reading, and grey when it
          hasn&apos;t been heard for that many days.
        </p>
      </div>

      {checked && checked.errors.length > 0 && dirty && (
        <ul className="mt-4 list-disc space-y-0.5 pl-5 text-sm text-destructive" role="alert">
          {checked.errors.map((e) => (
            <li key={e}>{e}</li>
          ))}
        </ul>
      )}

      <div className="mt-4 flex flex-wrap gap-2">
        <Button onClick={() => void save()} disabled={busy || !dirty || !checked?.config}>
          Save
        </Button>
        <Button
          variant="outline"
          onClick={() => {
            setDraft(toDraft(saved));
            setTests({});
          }}
          disabled={busy || !dirty}
        >
          Undo changes
        </Button>
        {fromSettings && (
          <Button variant="ghost" onClick={() => void reset()} disabled={busy}>
            Use server defaults
          </Button>
        )}
      </div>
    </div>
  );
}
