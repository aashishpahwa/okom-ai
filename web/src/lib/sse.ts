/**
 * A reader for `text/event-stream` bodies.
 *
 * EventSource can neither POST nor send the Better Auth bearer token, so a stream from the
 * API is read off `fetch` and split here. Feed it text as it arrives: it returns every event
 * that chunk completed and keeps the unfinished one for the next call. Comment lines (the
 * server's keep-alive) are dropped.
 */
export type StreamEvent = { event: string; data: string };

export function createEventParser(): (chunk: string) => StreamEvent[] {
  let buffer = '';
  return (chunk) => {
    // Normalised on the whole buffer, so a CRLF split across two chunks still joins.
    buffer = (buffer + chunk).replace(/\r\n/g, '\n');
    const events: StreamEvent[] = [];
    let boundary = buffer.indexOf('\n\n');
    while (boundary !== -1) {
      const block = buffer.slice(0, boundary);
      buffer = buffer.slice(boundary + 2);
      boundary = buffer.indexOf('\n\n');

      let event = 'message';
      const data: string[] = [];
      for (const line of block.split('\n')) {
        if (!line || line.startsWith(':')) continue;
        const colon = line.indexOf(':');
        const field = colon === -1 ? line : line.slice(0, colon);
        const value = colon === -1 ? '' : line.slice(colon + 1).replace(/^ /, '');
        if (field === 'event') event = value;
        else if (field === 'data') data.push(value);
      }
      if (data.length) events.push({ event, data: data.join('\n') });
    }
    return events;
  };
}
