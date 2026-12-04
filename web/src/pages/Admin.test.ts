import { describe, expect, it } from 'vitest';
import { websiteUrl } from './Admin';

describe('websiteUrl', () => {
  it('adds a scheme to what people actually type', () => {
    expect(websiteUrl('company.com')).toBe('https://company.com/');
    expect(websiteUrl('  company.com/pricing  ')).toBe('https://company.com/pricing');
  });

  it('keeps an explicit http or https URL', () => {
    expect(websiteUrl('http://company.com')).toBe('http://company.com/');
    expect(websiteUrl('https://sub.company.co.uk/path?q=1')).toBe(
      'https://sub.company.co.uk/path?q=1',
    );
  });

  it('refuses any other scheme', () => {
    // The public form writes this column, so an operator clicking a row must not be able
    // to run whatever the applicant typed.
    expect(websiteUrl('javascript:alert(document.cookie)')).toBeNull();
    expect(websiteUrl('JavaScript:alert(1)')).toBeNull();
    expect(websiteUrl('data:text/html,<script>alert(1)</script>')).toBeNull();
    expect(websiteUrl('vbscript:msgbox(1)')).toBeNull();
    expect(websiteUrl('file:///etc/passwd')).toBeNull();
  });

  it('has nothing to render for an empty or unparseable value', () => {
    expect(websiteUrl('')).toBeNull();
    expect(websiteUrl('   ')).toBeNull();
    expect(websiteUrl('http://')).toBeNull();
  });
});
