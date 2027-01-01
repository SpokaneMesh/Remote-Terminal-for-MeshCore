import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { BroadcastTelemetrySource } from '../types';

const mocks = vi.hoisted(() => ({
  api: {
    broadcastTelemetrySources: vi.fn(),
    broadcastTelemetryHistory: vi.fn(),
    setBroadcastTelemetryFavorite: vi.fn(),
    deleteBroadcastTelemetrySource: vi.fn(),
    refreshBroadcastTelemetry: vi.fn(),
  },
}));

vi.mock('../api', () => ({ api: mocks.api }));

import {
  BroadcastTelemetryView,
  batteryLevel,
  buildBroadcastTelemetryCsv,
  deleteConfirmText,
  formatAgo,
  sortSources,
  sourceDisplayName,
} from '../components/BroadcastTelemetryView';
import { parseHashConversation, getConversationHash } from '../utils/urlHash';

const NOW = Math.floor(Date.now() / 1000);

const SOURCE: BroadcastTelemetrySource = {
  source_id: '744f7c7f27327fdf',
  public_key: null,
  name: 'Mount Catherine',
  lat: null,
  lon: null,
  packet_count: 6,
  first_heard_at: NOW - 30 * 86400,
  last_heard_at: NOW - 2 * 3600,
  last_observer: 'N7JMV-RAVENS-RP',
  last_origin: 'scope4',
  last_snr: 10,
  last_rssi: -87,
  last_hops: 1,
  latest: {
    battery: { epoch: NOW - 3 * 3600, value: 4.14 },
    temperature: { epoch: NOW - 3 * 3600, value: 0 },
    noise: null,
  },
  series: [
    { kind: 'battery', channel: 0 },
    { kind: 'temperature', channel: 0 },
  ],
};

describe('BroadcastTelemetryView', () => {
  beforeEach(() => {
    mocks.api.broadcastTelemetrySources.mockReset();
    mocks.api.broadcastTelemetryHistory.mockReset();
  });

  it('lists sources with latest readings and feed status', async () => {
    mocks.api.broadcastTelemetrySources.mockResolvedValue({
      sources: [SOURCE],
      feeds: [
        {
          label: 'scope4',
          url: 'http://corescope-external:3000',
          last_poll_at: NOW - 60,
          last_success_at: NOW - 60,
          last_error: null,
          packets_seen: 6,
          packets_stored: 6,
        },
      ],
    });
    render(<BroadcastTelemetryView />);

    expect(await screen.findByText('Mount Catherine')).toBeInTheDocument();
    expect(screen.getByText('4.14 V')).toBeInTheDocument();
    expect(screen.getByText('0 °C')).toBeInTheDocument();
    expect(screen.getByText('2 h ago')).toBeInTheDocument();
    expect(screen.getByText('N7JMV-RAVENS-RP')).toBeInTheDocument();
    expect(screen.getByText('scope4')).toBeInTheDocument();
  });

  it('opens the history for a repeater', async () => {
    mocks.api.broadcastTelemetrySources.mockResolvedValue({ sources: [SOURCE], feeds: [] });
    mocks.api.broadcastTelemetryHistory.mockResolvedValue({
      source_id: SOURCE.source_id,
      samples: [
        { kind: 'battery', channel: 0, epoch: NOW - 7200, value: 4.1, status: 'value' },
        { kind: 'battery', channel: 0, epoch: NOW - 5400, value: 4.14, status: 'value' },
      ],
      packets: [
        {
          packet_hash: 'scope4:841bc0c3ebdb9437',
          marker: 'TVB1',
          kind: 'battery',
          channel: 0,
          first_epoch: NOW - 7200,
          last_epoch: NOW - 5400,
          sample_count: 2,
          heard_at: NOW - 5000,
          origin: 'scope4',
          observer: 'N7JMV-RAVENS-RP',
          snr: 10,
          rssi: -88,
          hops: 1,
        },
      ],
    });
    render(<BroadcastTelemetryView />);

    fireEvent.click(
      await screen.findByRole('button', { name: 'Show telemetry for Mount Catherine' })
    );
    await waitFor(() =>
      expect(mocks.api.broadcastTelemetryHistory).toHaveBeenCalledWith('744f7c7f27327fdf', 14)
    );
    expect(await screen.findByText('Packets heard')).toBeInTheDocument();
    expect(screen.getByText('TVB1')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '30d' }));
    await waitFor(() =>
      expect(mocks.api.broadcastTelemetryHistory).toHaveBeenCalledWith('744f7c7f27327fdf', 30)
    );
  });

  it('explains the empty state', async () => {
    mocks.api.broadcastTelemetrySources.mockResolvedValue({ sources: [], feeds: [] });
    render(<BroadcastTelemetryView />);
    expect(await screen.findByText(/No telemetry packets yet/)).toBeInTheDocument();
    expect(screen.getByText(/No CoreScope feed set up/)).toBeInTheDocument();
  });
});

describe('broadcast telemetry helpers', () => {
  it('formats ages and names', () => {
    expect(formatAgo(null)).toBe('never');
    expect(formatAgo(1000, 1030)).toBe('just now');
    expect(formatAgo(0, 3 * 86400)).toBe('3 days ago');
    expect(sourceDisplayName({ name: null, source_id: 'abcdef0123456789' })).toBe(
      'Unknown abcdef01'
    );
  });

  it('builds CSV with one row per sample', () => {
    const csv = buildBroadcastTelemetryCsv([
      { kind: 'temperature', channel: 0, epoch: 1704067200, value: 21, status: 'value' },
      { kind: 'battery', channel: 0, epoch: 1704067200, value: null, status: 'missing' },
    ]);
    const lines = csv.trim().split('\r\n');
    expect(lines[0]).toBe('time_utc,epoch,measurement,channel,value,unit,status');
    expect(lines[1]).toBe('2024-01-01T00:00:00.000Z,1704067200,temperature,0,21,°C,value');
    expect(lines[2]).toBe('2024-01-01T00:00:00.000Z,1704067200,battery,0,,V,missing');
  });

  it('round-trips the #telemetry URL hash', () => {
    window.location.hash = '#telemetry';
    expect(parseHashConversation()).toEqual({ type: 'telemetry', name: 'telemetry' });
    expect(
      getConversationHash({ type: 'telemetry', id: 'telemetry', name: 'Repeater Telemetry' })
    ).toBe('#telemetry');
    window.location.hash = '';
  });
});

describe('BroadcastTelemetryView favourites and delete', () => {
  const OLD: BroadcastTelemetrySource = {
    ...SOURCE,
    source_id: '0123456789abcdef',
    name: 'Old Hill',
    last_heard_at: NOW - 40 * 86400,
    packet_count: 3,
  };

  beforeEach(() => {
    mocks.api.broadcastTelemetrySources.mockReset();
    mocks.api.setBroadcastTelemetryFavorite.mockReset();
    mocks.api.deleteBroadcastTelemetrySource.mockReset();
    mocks.api.broadcastTelemetrySources.mockResolvedValue({ sources: [SOURCE, OLD], feeds: [] });
  });

  const rowNames = () =>
    screen
      .getAllByRole('button', { name: /^Show telemetry for / })
      .map((r) => r.getAttribute('aria-label')?.replace('Show telemetry for ', ''));

  it('sorts favourites first, then by last heard', () => {
    expect(sortSources([SOURCE, { ...OLD, favorite: true }]).map((s) => s.name)).toEqual([
      'Old Hill',
      'Mount Catherine',
    ]);
    expect(sortSources([OLD, SOURCE]).map((s) => s.name)).toEqual(['Mount Catherine', 'Old Hill']);
  });

  it('pins a repeater to the top with the star', async () => {
    mocks.api.setBroadcastTelemetryFavorite.mockResolvedValue({
      source_id: OLD.source_id,
      favorite: true,
    });
    render(<BroadcastTelemetryView />);
    await screen.findByText('Old Hill');
    expect(rowNames()).toEqual(['Mount Catherine', 'Old Hill']);

    fireEvent.click(screen.getByRole('button', { name: 'Pin Old Hill to the top' }));

    expect(mocks.api.setBroadcastTelemetryFavorite).toHaveBeenCalledWith(OLD.source_id, true);
    expect(rowNames()).toEqual(['Old Hill', 'Mount Catherine']);
    expect(screen.getByRole('button', { name: 'Unpin Old Hill' })).toHaveAttribute(
      'aria-pressed',
      'true'
    );
    // The star doesn't open the repeater's detail view.
    expect(mocks.api.broadcastTelemetryHistory).not.toHaveBeenCalled();
  });

  it('puts the star back if saving fails', async () => {
    mocks.api.setBroadcastTelemetryFavorite.mockRejectedValue(new Error('offline'));
    render(<BroadcastTelemetryView />);
    await screen.findByText('Old Hill');
    fireEvent.click(screen.getByRole('button', { name: 'Pin Old Hill to the top' }));
    expect(await screen.findByText('offline')).toBeInTheDocument();
    expect(rowNames()).toEqual(['Mount Catherine', 'Old Hill']);
  });

  it('deletes a repeater after confirming', async () => {
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true);
    mocks.api.deleteBroadcastTelemetrySource.mockResolvedValue({
      source_id: OLD.source_id,
      packets_removed: 3,
    });
    render(<BroadcastTelemetryView />);
    await screen.findByText('Old Hill');

    fireEvent.click(screen.getByRole('button', { name: 'Delete Old Hill' }));

    expect(confirm).toHaveBeenCalledWith(deleteConfirmText(OLD));
    await waitFor(() => expect(screen.queryByText('Old Hill')).not.toBeInTheDocument());
    expect(mocks.api.deleteBroadcastTelemetrySource).toHaveBeenCalledWith(OLD.source_id);
    expect(screen.getByText('Mount Catherine')).toBeInTheDocument();
    confirm.mockRestore();
  });

  it('keeps the repeater when the delete is cancelled', async () => {
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    render(<BroadcastTelemetryView />);
    await screen.findByText('Old Hill');
    fireEvent.click(screen.getByRole('button', { name: 'Delete Old Hill' }));
    expect(mocks.api.deleteBroadcastTelemetrySource).not.toHaveBeenCalled();
    expect(screen.getByText('Old Hill')).toBeInTheDocument();
    confirm.mockRestore();
  });

  it('says what deleting does', () => {
    expect(deleteConfirmText(OLD)).toBe(
      'Delete Old Hill and its stored telemetry (3 packets)? It only comes back if it sends telemetry again.'
    );
  });
});

describe('battery colours', () => {
  it('uses the agreed marks: low below 3.40 V, critical below 3.20 V', () => {
    expect(batteryLevel(null)).toBe('unknown');
    expect(batteryLevel(3.4)).toBe('ok');
    expect(batteryLevel(3.39)).toBe('low');
    expect(batteryLevel(3.2)).toBe('low');
    expect(batteryLevel(3.19)).toBe('critical');
  });

  it('colours the whole row', async () => {
    const at = (name: string, id: string, v: number): BroadcastTelemetrySource => ({
      ...SOURCE,
      source_id: id,
      name,
      latest: { ...SOURCE.latest, battery: { ...SOURCE.latest.battery!, value: v } },
    });
    mocks.api.broadcastTelemetrySources.mockResolvedValue({
      sources: [
        at('Fine', '1111111111111111', 4.1),
        at('Lowish', '2222222222222222', 3.35),
        at('Dying', '3333333333333333', 3.1),
      ],
      feeds: [],
    });
    render(<BroadcastTelemetryView />);
    const row = async (n: string) =>
      (await screen.findByRole('button', { name: `Show telemetry for ${n}` })).getAttribute(
        'data-battery'
      );
    expect(await row('Fine')).toBe('ok');
    expect(await row('Lowish')).toBe('low');
    expect(await row('Dying')).toBe('critical');
    expect(screen.getByRole('button', { name: 'Show telemetry for Dying' }).className).toContain(
      'text-red-600'
    );
    expect(screen.getByTitle('Low battery (below 3.40 V)')).toHaveTextContent('3.35');
  });
});

describe('battery colours follow the saved settings', () => {
  it('uses the marks the server sends', async () => {
    mocks.api.broadcastTelemetrySources.mockResolvedValue({
      sources: [
        {
          ...SOURCE,
          name: 'Mid',
          latest: { ...SOURCE.latest, battery: { ...SOURCE.latest.battery!, value: 3.45 } },
        },
      ],
      feeds: [],
      display: { battery_low_v: 3.5, battery_critical_v: 3.3, stale_days: 7 },
    });
    render(<BroadcastTelemetryView />);
    const row = await screen.findByRole('button', { name: 'Show telemetry for Mid' });
    expect(row.getAttribute('data-battery')).toBe('low');
    expect(screen.getByTitle('Low battery (below 3.50 V)')).toBeInTheDocument();
  });
});

describe('refresh button', () => {
  it('asks the server to check the feeds and shows its answer', async () => {
    mocks.api.broadcastTelemetrySources.mockResolvedValue({
      sources: [SOURCE],
      feeds: [
        {
          label: 'inwmesh',
          url: 'https://x',
          last_poll_at: null,
          last_success_at: null,
          last_error: null,
          packets_seen: 0,
          packets_stored: 0,
        },
      ],
    });
    mocks.api.refreshBroadcastTelemetry.mockResolvedValue({
      checked: false,
      detail: 'Feeds were checked recently; next manual check in 7 min.',
    });
    render(<BroadcastTelemetryView />);
    await screen.findByText('Mount Catherine');
    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    expect(await screen.findByTestId('refresh-notice')).toHaveTextContent(
      'next manual check in 7 min'
    );
    expect(mocks.api.refreshBroadcastTelemetry).toHaveBeenCalledTimes(1);
  });

  it('only reloads when no feed is set up', async () => {
    mocks.api.refreshBroadcastTelemetry.mockReset();
    mocks.api.broadcastTelemetrySources.mockClear();
    mocks.api.broadcastTelemetrySources.mockResolvedValue({ sources: [SOURCE], feeds: [] });
    render(<BroadcastTelemetryView />);
    await screen.findByText('Mount Catherine');
    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    await waitFor(() => expect(mocks.api.broadcastTelemetrySources).toHaveBeenCalledTimes(2));
    expect(mocks.api.refreshBroadcastTelemetry).not.toHaveBeenCalled();
  });
});
