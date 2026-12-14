'use client';

import { useState, type RefObject } from 'react';
import { History, Search, X } from 'lucide-react';

const RECENT_SEARCHES = 'job-radar-recent-searches-v1';

function readRecent(): string[] {
  try {
    const items = JSON.parse(localStorage.getItem(RECENT_SEARCHES) || '[]');
    return Array.isArray(items)
      ? items.filter((item) => typeof item === 'string').slice(0, 6)
      : [];
  } catch {
    return [];
  }
}

export function JobSearchField({
  inputRef,
  value,
  onChange,
}: {
  inputRef: RefObject<HTMLInputElement | null>;
  value: string;
  onChange: (value: string, immediate?: boolean) => void;
}) {
  const [recent, setRecent] = useState<string[]>([]);
  const [open, setOpen] = useState(false);

  function saveRecent(items: string[]) {
    setRecent(items);
    try {
      localStorage.setItem(RECENT_SEARCHES, JSON.stringify(items));
    } catch {
      // Search also works when the browser blocks local storage.
    }
  }

  function submit(text: string) {
    const query = text.trim();
    if (query)
      saveRecent(
        [query, ...readRecent().filter((item) => item !== query)].slice(0, 6),
      );
    setOpen(false);
    onChange(query, true);
    inputRef.current?.blur();
    document
      .getElementById('opportunities')
      ?.scrollIntoView({ block: 'start' });
  }

  return (
    <search className="job-search">
      <form
        className="search-field"
        onSubmit={(event) => {
          event.preventDefault();
          submit(value);
        }}
      >
        <Search size={19} />
        <input
          ref={inputRef}
          aria-label="搜索岗位、企业或专业"
          placeholder="搜索岗位、企业或专业"
          enterKeyHint="search"
          autoComplete="off"
          onKeyDown={(event) => {
            if (event.key === 'Escape') event.currentTarget.blur();
            if (event.key === 'Enter' && event.nativeEvent.isComposing)
              event.preventDefault();
          }}
          value={value}
          onFocus={() => {
            setRecent(readRecent());
            setOpen(true);
          }}
          onChange={(event) => {
            onChange(event.target.value);
            setOpen(true);
            if (window.scrollY > window.innerHeight / 2) {
              document
                .getElementById('opportunities')
                ?.scrollIntoView({ block: 'start' });
            }
          }}
        />
        {value ? (
          <button
            type="button"
            className="icon-btn"
            aria-label="清空搜索"
            onClick={() => {
              onChange('', true);
              inputRef.current?.focus();
            }}
          >
            <X size={16} />
          </button>
        ) : (
          <kbd className="kbd">/</kbd>
        )}
        <button type="submit" className="btn btn-primary job-search-submit">
          搜索
        </button>
        {open && !value.trim() && recent.length > 0 && (
          <section className="recent-queries" aria-label="最近搜索">
            <div>
              <History size={15} />
              最近搜索
              <button
                type="button"
                className="text-btn"
                onClick={() => saveRecent([])}
              >
                清空记录
              </button>
            </div>
            {recent.map((item) => (
              <button
                type="button"
                className="toggle-chip"
                key={item}
                onClick={() => submit(item)}
              >
                {item}
              </button>
            ))}
          </section>
        )}
      </form>
    </search>
  );
}
