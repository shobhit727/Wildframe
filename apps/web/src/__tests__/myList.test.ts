// Tests for the local My List helpers: reading, removing and toggling a saved title in the browser.
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { readMyList, removeFromMyList, toggleMyList } from '@/utils/myList';

const KEY = 'wildframe_my_list:u-1';

beforeEach(() => localStorage.clear());

describe('readMyList', () => {
  it('is empty without a user or stored list', () => {
    expect(readMyList(undefined)).toEqual([]);
    expect(readMyList('u-1')).toEqual([]);
  });

  it('keeps one list per account', () => {
    localStorage.setItem(KEY, JSON.stringify(['a']));
    expect(readMyList('u-1')).toEqual(['a']);
    expect(readMyList('u-2')).toEqual([]);
  });

  it('treats unparseable storage as an empty list', () => {
    localStorage.setItem(KEY, '{not json');
    expect(readMyList('u-1')).toEqual([]);
  });

  it('treats a stored value that is not an array as an empty list', () => {
    localStorage.setItem(KEY, JSON.stringify({ a: 1 }));
    expect(readMyList('u-1')).toEqual([]);
  });

  it('drops entries that are not string ids', () => {
    localStorage.setItem(KEY, JSON.stringify(['a', 3, null, 'b']));
    expect(readMyList('u-1')).toEqual(['a', 'b']);
  });
});

describe('toggleMyList', () => {
  it('adds a title and reports it is saved, then removes it', () => {
    expect(toggleMyList('u-1', 'a')).toBe(true);
    expect(toggleMyList('u-1', 'b')).toBe(true);
    expect(readMyList('u-1')).toEqual(['a', 'b']);

    expect(toggleMyList('u-1', 'a')).toBe(false);
    expect(readMyList('u-1')).toEqual(['b']);
  });

  it('recovers from corrupt storage by starting a fresh list', () => {
    localStorage.setItem(KEY, 'garbage');
    expect(toggleMyList('u-1', 'a')).toBe(true);
    expect(readMyList('u-1')).toEqual(['a']);
  });

  it('throws when storage cannot be written, so the caller can tell the viewer', () => {
    const spy = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('quota');
    });
    try {
      expect(() => toggleMyList('u-1', 'a')).toThrow();
    } finally {
      spy.mockRestore();
    }
  });
});

describe('removeFromMyList', () => {
  it('removes only the named title', () => {
    localStorage.setItem(KEY, JSON.stringify(['a', 'b']));
    removeFromMyList('u-1', 'a');
    expect(readMyList('u-1')).toEqual(['b']);
  });
});
