/** @type {import('tailwindcss').Config} */
import typography from "@tailwindcss/typography";

export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  darkMode: "class",
  theme: {
    extend: {
      colors: {
        bg: {
          app: "hsl(var(--bg-app) / <alpha-value>)",
          surface: "hsl(var(--bg-surface) / <alpha-value>)",
          muted: "hsl(var(--bg-muted) / <alpha-value>)",
          inset: "hsl(var(--bg-inset) / <alpha-value>)",
        },
        fg: {
          DEFAULT: "hsl(var(--fg-default) / <alpha-value>)",
          muted: "hsl(var(--fg-muted) / <alpha-value>)",
          subtle: "hsl(var(--fg-subtle) / <alpha-value>)",
          "on-accent": "hsl(var(--fg-on-accent) / <alpha-value>)",
        },
        border: {
          DEFAULT: "hsl(var(--border-default) / <alpha-value>)",
          strong: "hsl(var(--border-strong) / <alpha-value>)",
          focus: "hsl(var(--border-focus) / <alpha-value>)",
        },
        accent: {
          50: "hsl(var(--accent-50) / <alpha-value>)",
          100: "hsl(var(--accent-100) / <alpha-value>)",
          500: "hsl(var(--accent-500) / <alpha-value>)",
          600: "hsl(var(--accent-600) / <alpha-value>)",
          700: "hsl(var(--accent-700) / <alpha-value>)",
          fg: "hsl(var(--accent-fg) / <alpha-value>)",
        },
        danger: {
          500: "hsl(var(--danger-500) / <alpha-value>)",
          fg: "hsl(var(--danger-fg) / <alpha-value>)",
        },
        success: { 500: "hsl(var(--success-500) / <alpha-value>)" },
        warn: { 500: "hsl(var(--warn-500) / <alpha-value>)" },
      },
      borderRadius: {
        sm: "var(--radius-sm)",
        md: "var(--radius-md)",
        lg: "var(--radius-lg)",
      },
      boxShadow: {
        sm: "var(--shadow-sm)",
        md: "var(--shadow-md)",
        lg: "var(--shadow-lg)",
      },
      transitionDuration: {
        fast: "var(--motion-fast)",
        base: "var(--motion-base)",
      },
      typography: {
        DEFAULT: {
          css: {
            "--tw-prose-body": "hsl(var(--fg-muted))",
            "--tw-prose-headings": "hsl(var(--fg-default))",
            "--tw-prose-lead": "hsl(var(--fg-muted))",
            "--tw-prose-links": "hsl(var(--accent-600))",
            "--tw-prose-bold": "hsl(var(--fg-default))",
            "--tw-prose-counters": "hsl(var(--fg-subtle))",
            "--tw-prose-bullets": "hsl(var(--border-strong))",
            "--tw-prose-hr": "hsl(var(--border-default))",
            "--tw-prose-quotes": "hsl(var(--fg-muted))",
            "--tw-prose-quote-borders": "hsl(var(--border-default))",
            "--tw-prose-captions": "hsl(var(--fg-subtle))",
            "--tw-prose-code": "hsl(var(--fg-default))",
            "--tw-prose-pre-code": "hsl(var(--fg-default))",
            "--tw-prose-pre-bg": "hsl(var(--bg-inset))",
            "--tw-prose-th-borders": "hsl(var(--border-default))",
            "--tw-prose-td-borders": "hsl(var(--border-default))",
            code: {
              backgroundColor: "hsl(var(--bg-muted))",
              borderRadius: "var(--radius-sm)",
              padding: "0.15em 0.35em",
              fontWeight: "400",
            },
            "code::before": { content: '""' },
            "code::after": { content: '""' },
            "pre code": {
              backgroundColor: "transparent",
              padding: "0",
            },
          },
        },
      },
    },
  },
  plugins: [typography],
};
