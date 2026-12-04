import { describe, expect, it } from 'vitest';
import { createEventParser } from './sse';

describe('createEventParser', () => {
  it('returns events only once their blank line arrives', () => {
    const parse = createEventParser();
    expect(parse('event: progress\ndata: {"stage":')).toEqual([]);
    expect(parse('"thinking"}\n\nevent: result\ndata: {}\n')).toEqual([
      { event: 'progress', data: '{"stage":"thinking"}' },
    ]);
    expect(parse('\n')).toEqual([{ event: 'result', data: '{}' }]);
  });

  it('drops keep-alive comments and names an unnamed event "message"', () => {
    const parse = createEventParser();
    expect(parse(': keep-alive\n\ndata: plain\n\n')).toEqual([{ event: 'message', data: 'plain' }]);
  });

  it('joins multi-line data and reads CRLF split across chunks', () => {
    const parse = createEventParser();
    expect(parse('event: progress\r\ndata: one\r\ndata: two\r')).toEqual([]);
    expect(parse('\n\r\n')).toEqual([{ event: 'progress', data: 'one\ntwo' }]);
  });
});
