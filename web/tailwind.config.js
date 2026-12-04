/**
 * Tailwind is pointed at CSS custom properties rather than fixed hex values.
 *
 * The palette itself lives in `src/index.css`; this file only names it, so `bg-surface`
 * resolves to `var(--surface)` and no component ever carries a colour of its own. Okom's
 * identity is warm cream, deep green-black ink, lime and periwinkle accents, and
 * Bricolage Grotesque; change those there, not here.
 *
 * @type {import('tailwindcss').Config}
 */
export default {
  content: ['./index.html', './src/**/*.{js,ts,jsx,tsx}'],
  theme: {
    extend: {
      colors: {
        // ink, canvas and brand carry an alpha channel so `text-ink/60` and `bg-canvas/80`
        // work; a bare `var(--x)` colour silently drops its opacity modifier in Tailwind 3.
        canvas: 'rgb(var(--canvas-rgb) / <alpha-value>)',
        surface: 'var(--surface)',
        'surface-raised': 'var(--surface-raised)',
        'surface-hover': 'var(--surface-hover)',
        'surface-sunken': 'var(--surface-sunken)',
        line: 'var(--line)',
        'line-strong': 'var(--line-strong)',
        ink: 'rgb(var(--ink-rgb) / <alpha-value>)',
        'ink-muted': 'var(--ink-muted)',
        'ink-subtle': 'var(--ink-subtle)',
        // "brand" is the interactive tone: ink. A primary button is cream on ink.
        brand: 'rgb(var(--ink-rgb) / <alpha-value>)',
        'brand-hover': 'var(--brand-hover)',
        'brand-ink': 'var(--brand-ink)',
        'brand-soft': 'var(--brand-soft)',
        lime: 'var(--lime)',
        'lime-soft': 'var(--lime-soft)',
        peri: 'var(--peri)',
        'peri-soft': 'var(--peri-soft)',
        peach: 'var(--peach)',
        positive: 'var(--positive)',
        'positive-soft': 'var(--positive-soft)',
        caution: 'var(--caution)',
        'caution-soft': 'var(--caution-soft)',
        critical: 'var(--critical)',
        'critical-soft': 'var(--critical-soft)',
        info: 'var(--info)',
        'info-soft': 'var(--info-soft)',
        grid: 'var(--grid)',
      },
      fontFamily: {
        display: ['Bricolage Grotesque', 'Avenir Next', 'Helvetica Neue', 'Arial', 'sans-serif'],
        sans: ['Bricolage Grotesque', 'Avenir Next', 'Helvetica Neue', 'Arial', 'sans-serif'],
        serif: ['Instrument Serif', 'Georgia', 'Times New Roman', 'serif'],
        mono: ['Space Mono', 'ui-monospace', 'SFMono-Regular', 'Menlo', 'Consolas', 'monospace'],
      },
      fontSize: {
        // A tighter scale than Tailwind's default. Dense product UI lives between 11 and
        // 14px, and the default jump from text-xs to text-sm skips the size most of it
        // wants to be.
        '2xs': ['0.6875rem', { lineHeight: '1rem', letterSpacing: '0.01em' }],
      },
      borderRadius: {
        '3xl': '1.625rem',
        '4xl': '1.75rem',
      },
      maxWidth: {
        site: '1400px',
      },
      boxShadow: {
        subtle: 'var(--shadow-subtle)',
        raised: 'var(--shadow-raised)',
        overlay: 'var(--shadow-overlay)',
      },
      transitionTimingFunction: {
        house: 'cubic-bezier(0.22, 1, 0.36, 1)',
      },
      keyframes: {
        'fade-in': { from: { opacity: '0' }, to: { opacity: '1' } },
        'slide-up': {
          from: { opacity: '0', transform: 'translateY(6px)' },
          to: { opacity: '1', transform: 'translateY(0)' },
        },
        'slide-in-right': {
          from: { opacity: '0', transform: 'translateX(16px)' },
          to: { opacity: '1', transform: 'translateX(0)' },
        },
        'scale-in': {
          from: { opacity: '0', transform: 'scale(0.97)' },
          to: { opacity: '1', transform: 'scale(1)' },
        },
        shimmer: { from: { backgroundPosition: '-200% 0' }, to: { backgroundPosition: '200% 0' } },
        'pulse-ring': {
          '0%': { boxShadow: '0 0 0 0 var(--brand-soft)' },
          '70%': { boxShadow: '0 0 0 6px transparent' },
          '100%': { boxShadow: '0 0 0 0 transparent' },
        },
        reveal: {
          from: { opacity: '0', transform: 'translateY(12px)' },
          to: { opacity: '1', transform: 'translateY(0)' },
        },
        'grow-x': { from: { transform: 'scaleX(0)' }, to: { transform: 'scaleX(1)' } },
      },
      animation: {
        'fade-in': 'fade-in 140ms ease-out',
        'slide-up': 'slide-up 160ms cubic-bezier(0.22, 1, 0.36, 1)',
        'slide-in-right': 'slide-in-right 200ms cubic-bezier(0.22, 1, 0.36, 1)',
        'scale-in': 'scale-in 140ms cubic-bezier(0.22, 1, 0.36, 1)',
        shimmer: 'shimmer 1.6s linear infinite',
        'pulse-ring': 'pulse-ring 2s ease-out infinite',
        reveal: 'reveal 0.6s cubic-bezier(0.22, 1, 0.36, 1) both',
        // A hairline that fills over `--grow-x-ms`; the element sets the variable inline.
        'grow-x': 'grow-x var(--grow-x-ms) linear both',
      },
    },
  },
  plugins: [],
};
