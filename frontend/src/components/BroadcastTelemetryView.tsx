import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip as RechartsTooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { ArrowLeft, Download, RefreshCw, Star, Trash2 } from 'lucide-react';

import { api } from '../api';
import type {
  BroadcastTelemetryFeedStatus,
  BroadcastTelemetryHistoryResponse,
  BroadcastTelemetryKind,
  BroadcastTelemetrySample,
  BroadcastTelemetryDisplay,
  BroadcastTelemetrySource,
} from '../types';
import { cn } from '@/lib/utils';
import { Button } from './ui/button';

const REFRESH_MS = 60_000;
const DEFAULT_STALE_DAYS = 7;
/** Default battery marks (agreed 2026-12-25, same as the CoreScope battery alerts);
 * each install can change them in Settings → Repeater Telemetry. */
export const BATTERY_LOW_V = 3.4;
export const BATTERY_CRITICAL_V = 3.2;

export type BatteryLevel = 'ok' | 'low' | 'critical' | 'unknown';

export function batteryLevel(
  volts: number | null | undefined,
  lowV: number = BATTERY_LOW_V,
  criticalV: number = BATTERY_CRITICAL_V
): BatteryLevel {
  if (volts == null || !Number.isFinite(volts)) return 'unknown';
  if (volts < criticalV) return 'critical';
  if (volts < lowV) return 'low';
  return 'ok';
}

const BATTERY_ROW_CLASS: Record<BatteryLevel, string | false> = {
  ok: false,
  unknown: false,
  low: 'text-yellow-600 dark:text-yellow-400',
  critical: 'text-red-600 dark:text-red-400',
};

function batteryTitle(level: BatteryLevel, lowV: number, criticalV: number): string | undefined {
  if (level === 'low') return `Low battery (below ${lowV.toFixed(2)} V)`;
  if (level === 'critical') return `Critical battery (below ${criticalV.toFixed(2)} V)`;
  return undefined;
}
const DAY_OPTIONS = [7, 14, 30, 90] as const;

interface SeriesConfig {
  label: string;
  unit: string;
  decimals: number;
  color: string;
}

const KIND_CONFIG: Record<BroadcastTelemetryKind, SeriesConfig> = {
  battery: { label: 'Battery', unit: 'V', decimals: 2, color: '#22c55e' },
  temperature: { label: 'Temperature (MCU)', unit: '°C', decimals: 0, color: '#f59e0b' },
  noise: { label: 'Noise floor', unit: 'dBm', decimals: 0, color: '#8b5cf6' },
  external_voltage: { label: 'I²C voltage', unit: 'V', decimals: 2, color: '#0ea5e9' },
  external_current: { label: 'I²C current (30-min avg)', unit: 'A', decimals: 3, color: '#f97316' },
};

const TOOLTIP_STYLE = {
  contentStyle: {
    backgroundColor: 'hsl(var(--popover))',
    border: '1px solid hsl(var(--border))',
    borderRadius: '6px',
    fontSize: '11px',
    color: 'hsl(var(--popover-foreground))',
  },
  itemStyle: { color: 'hsl(var(--popover-foreground))' },
  labelStyle: { color: 'hsl(var(--muted-foreground))' },
} as const;

export function formatAgo(epoch: number | null, now: number = Date.now() / 1000): string {
  if (epoch == null) return 'never';
  const seconds = Math.max(0, Math.round(now - epoch));
  if (seconds < 90) return 'just now';
  if (seconds < 3600) return `${Math.round(seconds / 60)} min ago`;
  if (seconds < 172800) return `${Math.round(seconds / 3600)} h ago`;
  return `${Math.round(seconds / 86400)} days ago`;
}

function formatDateTime(epoch: number): string {
  return new Date(epoch * 1000).toLocaleString([], {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  });
}

function formatValue(kind: BroadcastTelemetryKind, value: number | null | undefined): string {
  if (value == null) return '—';
  const cfg = KIND_CONFIG[kind];
  return `${value.toFixed(cfg.decimals)} ${cfg.unit}`;
}

export function sourceDisplayName(source: Pick<BroadcastTelemetrySource, 'name' | 'source_id'>) {
  return source.name || `Unknown ${source.source_id.slice(0, 8)}`;
}

/** Favourites first, then most recently heard (the server sends this order too). */
export function sortSources(sources: BroadcastTelemetrySource[]): BroadcastTelemetrySource[] {
  return [...sources].sort(
    (a, b) => Number(!!b.favorite) - Number(!!a.favorite) || b.last_heard_at - a.last_heard_at
  );
}

export function deleteConfirmText(source: BroadcastTelemetrySource): string {
  return (
    `Delete ${sourceDisplayName(source)} and its stored telemetry (${source.packet_count} packets)? ` +
    'It only comes back if it sends telemetry again.'
  );
}

function FavoriteButton({
  source,
  onToggle,
}: {
  source: BroadcastTelemetrySource;
  onToggle: (source: BroadcastTelemetrySource) => void;
}) {
  const name = sourceDisplayName(source);
  return (
    <button
      type="button"
      className="rounded p-1 text-muted-foreground hover:bg-accent hover:text-foreground"
      aria-pressed={!!source.favorite}
      aria-label={source.favorite ? `Unpin ${name}` : `Pin ${name} to the top`}
      title={source.favorite ? 'Favourite: pinned to the top (click to unpin)' : 'Pin to the top'}
      onClick={(e) => {
        e.stopPropagation();
        onToggle(source);
      }}
      onKeyDown={(e) => e.stopPropagation()}
    >
      <Star className={cn('h-4 w-4', source.favorite && 'fill-amber-400 text-amber-400')} />
    </button>
  );
}

function DeleteButton({
  source,
  onDelete,
}: {
  source: BroadcastTelemetrySource;
  onDelete: (source: BroadcastTelemetrySource) => void;
}) {
  return (
    <button
      type="button"
      className="rounded p-1 text-muted-foreground hover:bg-destructive/10 hover:text-destructive"
      aria-label={`Delete ${sourceDisplayName(source)}`}
      title="Delete this repeater and its stored telemetry"
      onClick={(e) => {
        e.stopPropagation();
        onDelete(source);
      }}
      onKeyDown={(e) => e.stopPropagation()}
    >
      <Trash2 className="h-4 w-4" />
    </button>
  );
}

function seriesKey(kind: string, channel: number): string {
  return `${kind}:${channel}`;
}

function seriesLabel(kind: BroadcastTelemetryKind, channel: number): string {
  const base = KIND_CONFIG[kind]?.label ?? kind;
  if (kind === 'external_voltage' || kind === 'external_current') return `${base} ch ${channel}`;
  if (kind === 'noise' && channel === 2) return `${base} (radio 2)`;
  return base;
}

export function buildBroadcastTelemetryCsv(samples: BroadcastTelemetrySample[]): string {
  const lines = ['time_utc,epoch,measurement,channel,value,unit,status'];
  for (const s of samples) {
    const cfg = KIND_CONFIG[s.kind];
    lines.push(
      [
        new Date(s.epoch * 1000).toISOString(),
        s.epoch,
        s.kind,
        s.channel,
        s.value ?? '',
        cfg?.unit ?? '',
        s.status,
      ].join(',')
    );
  }
  return lines.join('\r\n') + '\r\n';
}

function FeedLine({ feeds }: { feeds: BroadcastTelemetryFeedStatus[] }) {
  if (feeds.length === 0) {
    return (
      <p className="text-xs text-muted-foreground">
        No CoreScope feed set up (Settings → Repeater Telemetry); only telemetry this radio hears is
        shown.
      </p>
    );
  }
  return (
    <ul className="space-y-0.5 text-xs text-muted-foreground">
      {feeds.map((f) => (
        <li key={f.label}>
          <span className="font-medium text-foreground">{f.label}</span>
          {f.last_error ? (
            <span className="text-destructive"> — error: {f.last_error}</span>
          ) : (
            <span> — checked {formatAgo(f.last_success_at)}</span>
          )}
        </li>
      ))}
    </ul>
  );
}

function SeriesChart({
  label,
  kind,
  data,
}: {
  label: string;
  kind: BroadcastTelemetryKind;
  data: { epoch: number; value: number | null }[];
}) {
  const cfg = KIND_CONFIG[kind];
  const values = data.map((d) => d.value).filter((v): v is number => v != null);
  if (values.length === 0) return null;
  const lo = Math.min(...values);
  const hi = Math.max(...values);
  const pad = hi === lo ? Math.abs(lo) * 0.05 || 1 : (hi - lo) * 0.1;
  const latest = [...data].reverse().find((d) => d.value != null);
  return (
    <section className="rounded-md border border-border p-3" aria-label={label}>
      <div className="mb-1 flex items-baseline justify-between gap-2">
        <h4 className="text-sm font-medium">{label}</h4>
        <span className="text-xs text-muted-foreground">
          latest {formatValue(kind, latest?.value)} · min {formatValue(kind, lo)} · max{' '}
          {formatValue(kind, hi)}
        </span>
      </div>
      <ResponsiveContainer width="100%" height={160}>
        <LineChart data={data} margin={{ top: 4, right: 8, bottom: 0, left: -8 }}>
          <CartesianGrid strokeDasharray="3 3" stroke="hsl(var(--border))" vertical={false} />
          <XAxis
            dataKey="epoch"
            type="number"
            domain={['dataMin', 'dataMax']}
            tick={{ fontSize: 10, fill: 'hsl(var(--muted-foreground))' }}
            tickLine={false}
            axisLine={false}
            tickFormatter={formatDateTime}
          />
          <YAxis
            domain={[lo - pad, hi + pad]}
            tick={{ fontSize: 10, fill: 'hsl(var(--muted-foreground))' }}
            tickLine={false}
            axisLine={false}
            tickFormatter={(v: number) => v.toFixed(cfg.decimals)}
          />
          <RechartsTooltip
            {...TOOLTIP_STYLE}
            cursor={{ stroke: 'hsl(var(--muted-foreground))', strokeDasharray: '3 3' }}
            labelFormatter={(v) => formatDateTime(Number(v))}
            formatter={(v) => [formatValue(kind, Number(v)), cfg.label]}
          />
          <Line
            type="linear"
            dataKey="value"
            stroke={cfg.color}
            strokeWidth={2}
            dot={false}
            activeDot={{ r: 4, stroke: 'hsl(var(--popover))', strokeWidth: 2 }}
            connectNulls={false}
            isAnimationActive={false}
          />
        </LineChart>
      </ResponsiveContainer>
    </section>
  );
}

function SourceDetail({
  source,
  onBack,
  onToggleFavorite,
  onDelete,
}: {
  source: BroadcastTelemetrySource;
  onBack: () => void;
  onToggleFavorite: (source: BroadcastTelemetrySource) => void;
  onDelete: (source: BroadcastTelemetrySource) => void;
}) {
  const [days, setDays] = useState<number>(14);
  const [history, setHistory] = useState<BroadcastTelemetryHistoryResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    setError(null);
    api
      .broadcastTelemetryHistory(source.source_id, days)
      .then((h) => !cancelled && setHistory(h))
      .catch((e: unknown) => !cancelled && setError(e instanceof Error ? e.message : String(e)));
    return () => {
      cancelled = true;
    };
  }, [source.source_id, days]);

  const grouped = useMemo(() => {
    const map = new Map<
      string,
      {
        kind: BroadcastTelemetryKind;
        channel: number;
        data: { epoch: number; value: number | null }[];
      }
    >();
    for (const s of history?.samples ?? []) {
      const key = seriesKey(s.kind, s.channel);
      if (!map.has(key)) map.set(key, { kind: s.kind, channel: s.channel, data: [] });
      map.get(key)!.data.push({ epoch: s.epoch, value: s.value });
    }
    const order: BroadcastTelemetryKind[] = [
      'battery',
      'temperature',
      'noise',
      'external_voltage',
      'external_current',
    ];
    return [...map.values()].sort(
      (a, b) => order.indexOf(a.kind) - order.indexOf(b.kind) || a.channel - b.channel
    );
  }, [history]);

  const downloadCsv = () => {
    if (!history) return;
    const blob = new Blob(['﻿', buildBroadcastTelemetryCsv(history.samples)], {
      type: 'text/csv;charset=utf-8;',
    });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `${sourceDisplayName(source).replace(/[^a-zA-Z0-9_-]+/g, '_')}_telemetry.csv`;
    a.click();
    URL.revokeObjectURL(url);
  };

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <Button variant="ghost" size="sm" onClick={onBack} aria-label="Back to all repeaters">
          <ArrowLeft className="h-4 w-4" />
        </Button>
        <FavoriteButton source={source} onToggle={onToggleFavorite} />
        <div className="min-w-0 flex-1">
          <h3 className="truncate text-base font-semibold">{sourceDisplayName(source)}</h3>
          <p className="font-mono text-xs text-muted-foreground">
            {source.public_key ?? `${source.source_id}…`}
          </p>
        </div>
        <div className="flex items-center gap-1" role="group" aria-label="Time range">
          {DAY_OPTIONS.map((d) => (
            <Button
              key={d}
              size="sm"
              variant={d === days ? 'secondary' : 'ghost'}
              onClick={() => setDays(d)}
            >
              {d}d
            </Button>
          ))}
        </div>
        <Button size="sm" variant="outline" onClick={downloadCsv} disabled={!history}>
          <Download className="mr-1 h-4 w-4" /> CSV
        </Button>
        <DeleteButton source={source} onDelete={onDelete} />
      </div>

      {error && <p className="text-sm text-destructive">{error}</p>}
      {history && grouped.length === 0 && (
        <p className="text-sm text-muted-foreground italic">No samples in the last {days} days.</p>
      )}
      <div className="grid gap-3 lg:grid-cols-2">
        {grouped.map((g) => (
          <SeriesChart
            key={seriesKey(g.kind, g.channel)}
            label={seriesLabel(g.kind, g.channel)}
            kind={g.kind}
            data={g.data}
          />
        ))}
      </div>

      {history && history.packets.length > 0 && (
        <section>
          <h4 className="mb-1 text-sm font-medium">Packets heard</h4>
          <div className="overflow-x-auto">
            <table className="w-full text-xs">
              <thead className="text-left text-muted-foreground">
                <tr>
                  <th className="py-1 pr-3 font-normal">Heard</th>
                  <th className="py-1 pr-3 font-normal">Type</th>
                  <th className="py-1 pr-3 font-normal">Samples</th>
                  <th className="py-1 pr-3 font-normal">Covers</th>
                  <th className="py-1 pr-3 font-normal">Heard by</th>
                  <th className="py-1 pr-3 font-normal">SNR / RSSI</th>
                </tr>
              </thead>
              <tbody>
                {history.packets.map((p) => (
                  <tr key={p.packet_hash} className="border-t border-border">
                    <td className="py-1 pr-3">{formatDateTime(p.heard_at)}</td>
                    <td className="py-1 pr-3 font-mono">{p.marker}</td>
                    <td className="py-1 pr-3">{p.sample_count}</td>
                    <td className="py-1 pr-3">
                      {formatDateTime(p.first_epoch)} – {formatDateTime(p.last_epoch)}
                    </td>
                    <td className="py-1 pr-3">
                      {p.observer ?? '—'}{' '}
                      <span className="text-muted-foreground">({p.origin})</span>
                    </td>
                    <td className="py-1 pr-3">
                      {p.snr ?? '—'} / {p.rssi ?? '—'}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}
    </div>
  );
}

export function BroadcastTelemetryView() {
  const [sources, setSources] = useState<BroadcastTelemetrySource[] | null>(null);
  const [display, setDisplay] = useState<BroadcastTelemetryDisplay | null>(null);
  const lowV = display?.battery_low_v ?? BATTERY_LOW_V;
  const criticalV = display?.battery_critical_v ?? BATTERY_CRITICAL_V;
  const staleDays = display?.stale_days ?? DEFAULT_STALE_DAYS;
  const [feeds, setFeeds] = useState<BroadcastTelemetryFeedStatus[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await api.broadcastTelemetrySources();
      setSources(res.sources);
      setDisplay(res.display ?? null);
      setFeeds(res.feeds);
      setError(null);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, []);

  // The refresh button also asks the server to check its CoreScope feeds now
  // (limited server-side to once per 10 minutes); the list then reloads.
  const refresh = useCallback(async () => {
    if (feeds.length > 0) {
      setLoading(true);
      try {
        const res = await api.refreshBroadcastTelemetry();
        setNotice(res.detail);
      } catch (e: unknown) {
        setNotice(e instanceof Error ? e.message : String(e));
      }
    }
    await load();
  }, [feeds.length, load]);

  useEffect(() => {
    void load();
    const id = window.setInterval(() => void load(), REFRESH_MS);
    return () => window.clearInterval(id);
  }, [load]);

  const toggleFavorite = useCallback(async (source: BroadcastTelemetrySource) => {
    const favorite = !source.favorite;
    const apply = (value: boolean) =>
      setSources((prev) =>
        prev
          ? sortSources(
              prev.map((s) => (s.source_id === source.source_id ? { ...s, favorite: value } : s))
            )
          : prev
      );
    apply(favorite);
    try {
      await api.setBroadcastTelemetryFavorite(source.source_id, favorite);
    } catch (e: unknown) {
      apply(!favorite);
      setError(e instanceof Error ? e.message : String(e));
    }
  }, []);

  const deleteSource = useCallback(async (source: BroadcastTelemetrySource) => {
    if (!window.confirm(deleteConfirmText(source))) return;
    try {
      await api.deleteBroadcastTelemetrySource(source.source_id);
      setSources((prev) => (prev ? prev.filter((s) => s.source_id !== source.source_id) : prev));
      setSelectedId((id) => (id === source.source_id ? null : id));
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, []);

  const selected = sources?.find((s) => s.source_id === selectedId) ?? null;
  const now = Date.now() / 1000;

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex items-start justify-between gap-3 border-b border-border px-4 py-3">
        <div className="min-w-0">
          <h2 className="text-lg font-semibold">Repeater Telemetry</h2>
          <p className="text-xs text-muted-foreground">
            Battery, temperature and noise history that repeaters send themselves (TTB1/TVB1/N1B1
            packets from repeater firmware that supports them), from observers via CoreScope and
            from this radio.
          </p>
          <div className="mt-1">
            <FeedLine feeds={feeds} />
            {notice && (
              <p className="text-xs text-muted-foreground" data-testid="refresh-notice">
                {notice}
              </p>
            )}
          </div>
        </div>
        <Button
          size="sm"
          variant="outline"
          onClick={() => void refresh()}
          disabled={loading}
          aria-label="Refresh"
          title={
            feeds.length
              ? 'Check the CoreScope feeds now (at most every 10 minutes) and reload'
              : 'Reload'
          }
        >
          <RefreshCw className={cn('h-4 w-4', loading && 'animate-spin')} />
        </Button>
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto px-4 py-3">
        {error && <p className="mb-2 text-sm text-destructive">{error}</p>}
        {selected ? (
          <SourceDetail
            source={selected}
            onBack={() => setSelectedId(null)}
            onToggleFavorite={(s) => void toggleFavorite(s)}
            onDelete={(s) => void deleteSource(s)}
          />
        ) : sources === null ? (
          <p className="text-sm text-muted-foreground">Loading…</p>
        ) : sources.length === 0 ? (
          <p className="text-sm text-muted-foreground italic">
            No telemetry packets yet. Repeaters whose firmware supports telemetry broadcasts send
            them after
            <code className="mx-1">set data.tx path …</code> and
            <code className="mx-1">send telemetry.tx now</code> (or on their schedule).
          </p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="text-left text-xs text-muted-foreground">
                <tr>
                  <th className="w-8 py-1.5 pr-1 font-normal">
                    <span className="sr-only">Favourite</span>
                  </th>
                  <th className="py-1.5 pr-3 font-normal">Repeater</th>
                  <th className="py-1.5 pr-3 font-normal">Last heard</th>
                  <th className="py-1.5 pr-3 text-right font-normal">Battery</th>
                  <th className="py-1.5 pr-3 text-right font-normal">Temp</th>
                  <th className="py-1.5 pr-3 text-right font-normal">Noise</th>
                  <th className="py-1.5 pr-3 font-normal">Heard by</th>
                  <th className="py-1.5 pr-1 text-right font-normal">Packets</th>
                  <th className="w-8 py-1.5 font-normal">
                    <span className="sr-only">Delete</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {sources.map((s) => {
                  const stale = now - s.last_heard_at > staleDays * 86400;
                  const level = batteryLevel(s.latest.battery?.value, lowV, criticalV);
                  return (
                    <tr
                      key={s.source_id}
                      className={cn(
                        'cursor-pointer border-t border-border hover:bg-accent/50',
                        stale && 'text-muted-foreground',
                        BATTERY_ROW_CLASS[level]
                      )}
                      data-battery={level}
                      onClick={() => setSelectedId(s.source_id)}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter' || e.key === ' ') {
                          e.preventDefault();
                          setSelectedId(s.source_id);
                        }
                      }}
                      tabIndex={0}
                      role="button"
                      aria-label={`Show telemetry for ${sourceDisplayName(s)}`}
                    >
                      <td className="py-1.5 pr-1">
                        <FavoriteButton source={s} onToggle={(x) => void toggleFavorite(x)} />
                      </td>
                      <td className="py-1.5 pr-3">
                        <div className="font-medium">{sourceDisplayName(s)}</div>
                        <div className="font-mono text-xs text-muted-foreground">{s.source_id}</div>
                      </td>
                      <td className="py-1.5 pr-3 whitespace-nowrap">
                        {formatAgo(s.last_heard_at, now)}
                      </td>
                      <td
                        className={cn(
                          'py-1.5 pr-3 text-right tabular-nums',
                          level === 'critical' && 'font-semibold'
                        )}
                        title={batteryTitle(level, lowV, criticalV)}
                      >
                        {formatValue('battery', s.latest.battery?.value)}
                      </td>
                      <td className="py-1.5 pr-3 text-right tabular-nums">
                        {formatValue('temperature', s.latest.temperature?.value)}
                      </td>
                      <td className="py-1.5 pr-3 text-right tabular-nums">
                        {formatValue('noise', s.latest.noise?.value)}
                      </td>
                      <td className="py-1.5 pr-3">
                        {s.last_observer ?? '—'}
                        {s.last_origin && (
                          <span className="text-xs text-muted-foreground"> ({s.last_origin})</span>
                        )}
                      </td>
                      <td className="py-1.5 pr-1 text-right tabular-nums">{s.packet_count}</td>
                      <td className="py-1.5">
                        <DeleteButton source={s} onDelete={(x) => void deleteSource(x)} />
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
