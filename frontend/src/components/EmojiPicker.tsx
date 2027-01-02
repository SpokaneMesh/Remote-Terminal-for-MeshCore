import { useEffect, useMemo, useRef, useState } from 'react';
import { Smile } from 'lucide-react';
import { cn } from '@/lib/utils';
import { EMOJI_CATEGORIES, searchEmoji, type EmojiEntry } from '../utils/emojiData';

const RECENT_KEY = 'remoteterm-recent-emoji';
const MAX_RECENT = 16;

/** True for a desktop browser: a mouse/trackpad that can hover and a wide window. */
export function useIsDesktopPointer(): boolean {
  const query = '(hover: hover) and (pointer: fine) and (min-width: 768px)';
  const get = () =>
    typeof window !== 'undefined' &&
    typeof window.matchMedia === 'function' &&
    window.matchMedia(query).matches;
  const [desktop, setDesktop] = useState(get);
  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return;
    const mq = window.matchMedia(query);
    const onChange = () => setDesktop(mq.matches);
    mq.addEventListener?.('change', onChange);
    return () => mq.removeEventListener?.('change', onChange);
  }, []);
  return desktop;
}

function loadRecent(): string[] {
  try {
    const value = JSON.parse(localStorage.getItem(RECENT_KEY) || '[]');
    return Array.isArray(value)
      ? value.filter((v) => typeof v === 'string').slice(0, MAX_RECENT)
      : [];
  } catch {
    return [];
  }
}

function saveRecent(emoji: string): string[] {
  const next = [emoji, ...loadRecent().filter((e) => e !== emoji)].slice(0, MAX_RECENT);
  try {
    localStorage.setItem(RECENT_KEY, JSON.stringify(next));
  } catch {
    // storage full or blocked: recent list just isn't kept
  }
  return next;
}

export function EmojiPicker({
  onPick,
  disabled,
}: {
  onPick: (emoji: string) => void;
  disabled?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [recent, setRecent] = useState<string[]>(loadRecent);
  const [category, setCategory] = useState(EMOJI_CATEGORIES[0].id);
  const rootRef = useRef<HTMLDivElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (!open) return;
    searchRef.current?.focus();
    const onDown = (e: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener('mousedown', onDown);
    return () => document.removeEventListener('mousedown', onDown);
  }, [open]);

  const results = useMemo(() => searchEmoji(query), [query]);
  const shown: EmojiEntry[] = query.trim()
    ? results
    : (EMOJI_CATEGORIES.find((c) => c.id === category)?.emojis ?? []);

  const pick = (emoji: string) => {
    setRecent(saveRecent(emoji));
    onPick(emoji);
  };

  return (
    <div ref={rootRef} className="relative flex-shrink-0">
      <button
        type="button"
        className={cn(
          'flex h-10 w-10 items-center justify-center rounded-md border border-input text-muted-foreground',
          'hover:bg-accent hover:text-foreground disabled:cursor-not-allowed disabled:opacity-50',
          open && 'bg-accent text-foreground'
        )}
        aria-label="Add emoji"
        aria-expanded={open}
        title="Add emoji"
        disabled={disabled}
        onClick={() => setOpen((o) => !o)}
      >
        <Smile className="h-5 w-5" />
      </button>
      {open && (
        <div
          role="dialog"
          aria-label="Emoji"
          className="absolute bottom-12 left-0 z-50 w-80 rounded-md border border-border bg-popover p-2 text-popover-foreground shadow-lg"
          onKeyDown={(e) => {
            if (e.key === 'Escape') {
              e.stopPropagation();
              setOpen(false);
            }
          }}
        >
          <input
            ref={searchRef}
            type="text"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search emoji"
            aria-label="Search emoji"
            className="mb-2 h-8 w-full rounded-md border border-input bg-background px-2 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            onKeyDown={(e) => {
              if (e.key === 'Enter') {
                e.preventDefault();
                if (shown[0]) pick(shown[0].e);
              }
            }}
          />
          {!query.trim() && (
            <div className="mb-1 flex gap-0.5 border-b border-border pb-1" role="tablist">
              {EMOJI_CATEGORIES.map((c) => (
                <button
                  key={c.id}
                  type="button"
                  role="tab"
                  aria-selected={c.id === category}
                  aria-label={c.label}
                  title={c.label}
                  className={cn(
                    'flex h-8 w-8 items-center justify-center rounded text-lg hover:bg-accent',
                    c.id === category && 'bg-accent'
                  )}
                  onClick={() => setCategory(c.id)}
                >
                  {c.icon}
                </button>
              ))}
            </div>
          )}
          {!query.trim() && recent.length > 0 && (
            <>
              <div className="px-1 pt-1 text-[0.6875rem] text-muted-foreground">Recently used</div>
              <EmojiGrid emojis={recent.map((e) => ({ e, n: '' }))} onPick={pick} label="Recent" />
              <div className="px-1 pt-1 text-[0.6875rem] text-muted-foreground">
                {EMOJI_CATEGORIES.find((c) => c.id === category)?.label}
              </div>
            </>
          )}
          {shown.length === 0 ? (
            <p className="px-1 py-4 text-center text-sm text-muted-foreground">No emoji found</p>
          ) : (
            <div className="max-h-52 overflow-y-auto">
              <EmojiGrid emojis={shown} onPick={pick} label="Emoji" />
            </div>
          )}
          <p className="mt-1 px-1 text-[0.6875rem] text-muted-foreground">
            Each emoji uses about 4 bytes of the message.
          </p>
        </div>
      )}
    </div>
  );
}

function EmojiGrid({
  emojis,
  onPick,
  label,
}: {
  emojis: EmojiEntry[];
  onPick: (emoji: string) => void;
  label: string;
}) {
  return (
    <div className="grid grid-cols-8 gap-0.5" aria-label={label}>
      {emojis.map((entry, i) => (
        <button
          key={`${entry.e}-${i}`}
          type="button"
          className="flex h-8 w-8 items-center justify-center rounded text-xl hover:bg-accent"
          title={entry.n || undefined}
          aria-label={entry.n ? `${entry.e} ${entry.n.split(' ')[0]}` : entry.e}
          onClick={() => onPick(entry.e)}
        >
          {entry.e}
        </button>
      ))}
    </div>
  );
}
