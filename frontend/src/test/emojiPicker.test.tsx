import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../components/ui/sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

import { MessageInput } from '../components/MessageInput';
import { searchEmoji } from '../utils/emojiData';

function mockMatchMedia(matches: boolean) {
  window.matchMedia = vi.fn().mockImplementation((query: string) => ({
    matches,
    media: query,
    onchange: null,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    addListener: vi.fn(),
    removeListener: vi.fn(),
    dispatchEvent: vi.fn(),
  })) as unknown as typeof window.matchMedia;
}

const flushFrame = () =>
  act(async () => {
    await new Promise((r) => requestAnimationFrame(() => r(null)));
  });

describe('emoji picker in the message box', () => {
  const original = window.matchMedia;
  beforeEach(() => localStorage.clear());
  afterEach(() => {
    window.matchMedia = original;
  });

  const renderInput = () =>
    render(
      <MessageInput onSend={vi.fn()} disabled={false} conversationType="channel" senderName="Me" />
    );

  it('is not shown on phones and touch screens', () => {
    mockMatchMedia(false);
    renderInput();
    expect(screen.queryByRole('button', { name: 'Add emoji' })).toBeNull();
  });

  it('inserts the emoji at the cursor and remembers it as recent', async () => {
    mockMatchMedia(true);
    renderInput();
    const box = screen.getByRole('textbox', { name: /message/i }) as HTMLTextAreaElement;
    fireEvent.change(box, { target: { value: 'hello world' } });
    box.setSelectionRange(5, 5);

    fireEvent.click(screen.getByRole('button', { name: 'Add emoji' }));
    expect(screen.getByRole('dialog', { name: 'Emoji' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('tab', { name: 'Gestures' }));
    fireEvent.click(screen.getByRole('button', { name: '👍 thumbs' }));
    await flushFrame();

    expect(box.value).toBe('hello👍 world');
    expect(box.selectionStart).toBe(5 + '👍'.length);
    expect(JSON.parse(localStorage.getItem('remoteterm-recent-emoji') || '[]')).toEqual(['👍']);
    expect(screen.getByText('Recently used')).toBeInTheDocument();
  });

  it('searches by name and picks the first result with Enter', async () => {
    mockMatchMedia(true);
    renderInput();
    fireEvent.click(screen.getByRole('button', { name: 'Add emoji' }));
    const search = screen.getByRole('textbox', { name: 'Search emoji' });
    fireEvent.change(search, { target: { value: 'antenna' } });
    expect(screen.getByRole('button', { name: '📡 satellite' })).toBeInTheDocument();
    fireEvent.keyDown(search, { key: 'Enter' });
    await flushFrame();
    const box = screen.getByRole('textbox', { name: /message/i }) as HTMLTextAreaElement;
    expect(box.value).toBe('📡');
    fireEvent.change(search, { target: { value: 'zzzzqq' } });
    expect(screen.getByText('No emoji found')).toBeInTheDocument();
  });

  it('closes with Escape', () => {
    mockMatchMedia(true);
    renderInput();
    fireEvent.click(screen.getByRole('button', { name: 'Add emoji' }));
    fireEvent.keyDown(screen.getByRole('textbox', { name: 'Search emoji' }), { key: 'Escape' });
    expect(screen.queryByRole('dialog', { name: 'Emoji' })).toBeNull();
  });
});

describe('searchEmoji', () => {
  it('matches word starts and all words', () => {
    expect(searchEmoji('thumb up').map((e) => e.e)).toEqual(['👍']);
    expect(searchEmoji('rain').length).toBeGreaterThan(2);
    expect(searchEmoji('')).toEqual([]);
  });
});
