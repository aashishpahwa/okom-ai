import { describe, expect, it } from 'vitest';
import { ApiError } from './api';
import { UNREACHABLE_MESSAGE, errorMessage } from './useApi';

describe('errorMessage', () => {
  it('passes the API message through', () => {
    expect(errorMessage(new ApiError(402, 'credits', 'Out of credits'))).toBe('Out of credits');
  });

  it('turns the browser\'s "Failed to fetch" into something a person can act on', () => {
    expect(errorMessage(new TypeError('Failed to fetch'))).toBe(UNREACHABLE_MESSAGE);
    expect(errorMessage(new TypeError('NetworkError when attempting to fetch resource.'))).toBe(
      UNREACHABLE_MESSAGE,
    );
    expect(errorMessage(new TypeError('Load failed'))).toBe(UNREACHABLE_MESSAGE);
  });

  it('keeps other errors and the fallback', () => {
    expect(errorMessage(new TypeError('x is not a function'))).toBe('x is not a function');
    expect(errorMessage(new Error('boom'))).toBe('boom');
    expect(errorMessage('?', 'Could not send')).toBe('Could not send');
  });
});
