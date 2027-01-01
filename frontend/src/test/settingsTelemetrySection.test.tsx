import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
  api: {
    broadcastTelemetrySettings: vi.fn(),
    saveBroadcastTelemetrySettings: vi.fn(),
    resetBroadcastTelemetrySettings: vi.fn(),
    testBroadcastTelemetryFeed: vi.fn(),
  },
}));

vi.mock('../api', () => ({ api: mocks.api }));
vi.mock('../components/ui/sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

import {
  PUBLIC_CORESCOPE_FEED,
  SettingsTelemetrySection,
  validateDraft,
} from '../components/settings/SettingsTelemetrySection';
import type { BroadcastTelemetryConfig } from '../types';

const DEFAULTS: BroadcastTelemetryConfig = {
  feeds: [],
  channels: ['#inwm-telemetry'],
  poll_hours: 6,
  backfill_days: 60,
  keep_days: 90,
  battery_low_v: 3.4,
  battery_critical_v: 3.2,
  stale_days: 7,
};

const draftOf = (over: Partial<Record<string, string>> = {}) => ({
  feeds: [],
  channels: ['#inwm-telemetry'],
  poll_hours: '6',
  backfill_days: '60',
  keep_days: '90',
  battery_low_v: '3.40',
  battery_critical_v: '3.20',
  stale_days: '7',
  ...over,
});

describe('validateDraft', () => {
  it('accepts good values and trims feed addresses', () => {
    const r = validateDraft({
      ...draftOf(),
      feeds: [{ label: 'x', url: ' https://scope.example.org/ ', kind: 'api', enabled: true }],
    });
    expect(r.errors).toEqual([]);
    expect(r.config?.feeds[0].url).toBe('https://scope.example.org');
    expect(r.config?.battery_low_v).toBe(3.4);
  });

  it('explains what is wrong', () => {
    const r = validateDraft({
      ...draftOf({ battery_critical_v: '3.5', poll_hours: '1', keep_days: '1.5' }),
      feeds: [
        { label: 'a', url: 'ftp://x', kind: 'api', enabled: true },
        { label: 'A', url: 'http://y', kind: 'packets', enabled: true },
      ],
    });
    expect(r.config).toBeNull();
    expect(r.errors.join('\n')).toMatch(/between 3 and 168/);
    expect(r.errors.join('\n')).toMatch(/must be between 7 and 3650|whole number/);
    expect(r.errors.join('\n')).toMatch(/must be below the yellow/);
    expect(r.errors.join('\n')).toMatch(/http:\/\/ or https:\/\//);
    expect(r.errors.join('\n')).toMatch(/two feeds have this name/);
  });
});

describe('SettingsTelemetrySection', () => {
  beforeEach(() => {
    Object.values(mocks.api).forEach((fn) => fn.mockReset());
    mocks.api.broadcastTelemetrySettings.mockResolvedValue({
      config: DEFAULTS,
      saved: false,
      defaults: DEFAULTS,
    });
  });

  it('says the server defaults apply until saved, adds the public CoreScope and saves', async () => {
    const savedConfig = { ...DEFAULTS, feeds: [PUBLIC_CORESCOPE_FEED] };
    mocks.api.saveBroadcastTelemetrySettings.mockResolvedValue({
      config: savedConfig,
      saved: true,
      defaults: DEFAULTS,
    });
    render(<SettingsTelemetrySection />);
    expect(await screen.findByTestId('telemetry-env-note')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();

    fireEvent.click(screen.getByRole('button', { name: /Add Inland NW Mesh CoreScope/ }));
    expect(screen.getByLabelText('Address')).toHaveValue('https://scope.inwmesh.org');
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    await waitFor(() =>
      expect(mocks.api.saveBroadcastTelemetrySettings).toHaveBeenCalledWith(savedConfig)
    );
    await waitFor(() => expect(screen.queryByTestId('telemetry-env-note')).toBeNull());
    expect(screen.queryByRole('button', { name: /Add Inland NW Mesh CoreScope/ })).toBeNull();
    expect(screen.getByRole('button', { name: 'Use server defaults' })).toBeInTheDocument();
  });

  it('tests a feed and shows the answer', async () => {
    mocks.api.broadcastTelemetrySettings.mockResolvedValue({
      config: { ...DEFAULTS, feeds: [PUBLIC_CORESCOPE_FEED] },
      saved: true,
      defaults: DEFAULTS,
    });
    mocks.api.testBroadcastTelemetryFeed.mockResolvedValue({
      ok: true,
      detail: 'Telemetry API answered: 12 repeaters in the last 30 days',
    });
    render(<SettingsTelemetrySection />);
    fireEvent.click(await screen.findByRole('button', { name: 'Test' }));
    expect(await screen.findByRole('status')).toHaveTextContent('12 repeaters');
    expect(mocks.api.testBroadcastTelemetryFeed).toHaveBeenCalledWith(
      'https://scope.inwmesh.org',
      'api'
    );
  });

  it('blocks saving bad values and lists the problem', async () => {
    render(<SettingsTelemetrySection />);
    const red = await screen.findByLabelText('Red below (V)');
    fireEvent.change(red, { target: { value: '3.6' } });
    expect(await screen.findByRole('alert')).toHaveTextContent(/below the yellow/);
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: 'Undo changes' }));
    expect(screen.getByLabelText('Red below (V)')).toHaveValue(3.2);
  });

  it('goes back to the server defaults after confirming', async () => {
    mocks.api.broadcastTelemetrySettings.mockResolvedValue({
      config: { ...DEFAULTS, keep_days: 30 },
      saved: true,
      defaults: DEFAULTS,
    });
    mocks.api.resetBroadcastTelemetrySettings.mockResolvedValue({
      config: DEFAULTS,
      saved: false,
      defaults: DEFAULTS,
    });
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true);
    render(<SettingsTelemetrySection />);
    fireEvent.click(await screen.findByRole('button', { name: 'Use server defaults' }));
    expect(await screen.findByTestId('telemetry-env-note')).toBeInTheDocument();
    expect(screen.getByLabelText('Keep history for (days)')).toHaveValue(90);
    confirm.mockRestore();
  });

  it('edits the telemetry channels', async () => {
    const saved = { ...DEFAULTS, channels: ['#inwm-telemetry', '#other'] };
    mocks.api.saveBroadcastTelemetrySettings.mockResolvedValue({
      config: saved,
      saved: true,
      defaults: DEFAULTS,
    });
    render(<SettingsTelemetrySection />);
    fireEvent.click(await screen.findByRole('button', { name: 'Add channel' }));
    fireEvent.change(screen.getByLabelText('Telemetry channel 2'), { target: { value: 'nohash' } });
    expect(await screen.findByRole('alert')).toHaveTextContent(/#name or a 32-digit hex/);
    fireEvent.change(screen.getByLabelText('Telemetry channel 2'), { target: { value: '#Other' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() =>
      expect(mocks.api.saveBroadcastTelemetrySettings).toHaveBeenCalledWith(
        expect.objectContaining({ channels: ['#inwm-telemetry', '#other'] })
      )
    );
  });

  it('offers to put the default channel back after removing it', async () => {
    render(<SettingsTelemetrySection />);
    fireEvent.click(await screen.findByRole('button', { name: 'Remove channel #inwm-telemetry' }));
    expect(screen.getByText(/telemetry sent on a channel is ignored/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Add #inwm-telemetry' }));
    expect(screen.getByLabelText('Telemetry channel 1')).toHaveValue('#inwm-telemetry');
  });
});
