import { describe, expect, it } from 'vitest';
import { isUrl, shortUrl } from './DataCell';

describe('DataCell helpers', () => {
  it('recognises only absolute http(s) addresses as links', () => {
    expect(isUrl('https://www.linkedin.com/posts/acme_ai-training-123')).toBe(true);
    expect(isUrl('linkedin.com/posts/acme')).toBe(false);
    expect(isUrl('Hygenco, a green hydrogen company')).toBe(false);
    expect(isUrl({ url: 'https://x.test' })).toBe(false);
  });

  it('shows the address without its scheme, trimmed to fit a cell', () => {
    expect(shortUrl('https://www.fueler.io/blog/indian-startups/')).toBe('fueler.io/blog/indian-startups');
    expect(shortUrl(`https://a.test/${'x'.repeat(80)}`)).toHaveLength(48);
  });
});
