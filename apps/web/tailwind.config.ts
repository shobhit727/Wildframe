import type { Config } from "tailwindcss";

const config: Config = {
  content: [
    "./src/pages/**/*.{js,ts,jsx,tsx,mdx}",
    "./src/components/**/*.{js,ts,jsx,tsx,mdx}",
    "./src/app/**/*.{js,ts,jsx,tsx,mdx}",
  ],
  theme: {
    extend: {
      colors: {
        // Every surface is a step of one violet-black ink, so panels read as depth
        // and not as separate greys. `dark`, `zinc` and `gray` are the same
        // ramp under the names the code already uses.
        //
        //   night     page background
        //   dark.900  raised panel
        //   dark.800  form field, the lightest surface text sits on
        white: "#ffffff",
        black: "#0a0620",
        night: "#130c33",
        // Muted text, for the second and third levels of the type hierarchy.
        // Both clear WCAG AA (4.5:1) on every surface above, form fields
        // included. `tests/color-contrast.test.ts` re-checks the ratios.
        muted: {
          DEFAULT: "#b9b1e6",
          subtle: "#aaa1dd",
        },
        // Lilac marks what is chosen or linked. As a fill it carries dark `ink`
        // text, never white: white on lilac is about 2:1. `brand-400` is the
        // value for lilac text and links.
        ink: "#0f0928",
        brand: {
          DEFAULT: "#c5a6ff",
          300: "#e0d0ff",
          400: "#cdb3ff",
          500: "#c5a6ff",
          600: "#d9c4ff",
        },
        // House inks used as flat areas (see components/cast/inks.ts).
        cobalt: "#3f39f5",
        violet: "#8a3ffc",
        pale: "#a9d0ff",
        dark: {
          50: "#ffffff",
          100: "#ebe7ff",
          200: "#d8d2f7",
          300: "#c8c0ee",
          400: "#b9b1e6",
          500: "#8b7fd0",
          600: "#5e4fb8",
          700: "#3b2d8a",
          800: "#2a1e6b",
          850: "#231862",
          900: "#1d1450",
          950: "#130c33",
        },
        zinc: {
          100: "#ebe7ff",
          200: "#d8d2f7",
          300: "#c8c0ee",
          400: "#b9b1e6",
          500: "#8b7fd0",
          600: "#5546ad",
          700: "#3b2d8a",
          800: "#2a1e6b",
          900: "#1d1450",
          950: "#130c33",
        },
        gray: {
          100: "#ebe7ff",
          200: "#d8d2f7",
          300: "#c8c0ee",
          400: "#b9b1e6",
          500: "#8b7fd0",
          600: "#5546ad",
          700: "#3b2d8a",
          800: "#2a1e6b",
          900: "#1d1450",
          950: "#130c33",
        },
        // Red means danger or failure and nothing else.
        red: {
          50: "#fff1ee",
          100: "#ffdfd9",
          200: "#ffc9cf",
          300: "#ffb0b9",
          400: "#ff8f9c",
          500: "#f2475c",
          600: "#cf2740",
          700: "#b01d34",
          800: "#7e261b",
          900: "#5c1c14",
        },
      },
      fontFamily: {
        sans: ["Archivo", "ui-sans-serif", "system-ui", "sans-serif"],
        mono: ["ui-monospace", "SFMono-Regular", "Menlo", "monospace"],
      },
      fontSize: {
        xs: ["0.75rem", { lineHeight: "1rem" }],
        sm: ["0.875rem", { lineHeight: "1.25rem" }],
        base: ["1rem", { lineHeight: "1.5rem" }],
        lg: ["1.125rem", { lineHeight: "1.75rem" }],
        xl: ["1.25rem", { lineHeight: "1.75rem" }],
        "2xl": ["1.5rem", { lineHeight: "2rem" }],
        "3xl": ["1.875rem", { lineHeight: "2.25rem" }],
        "4xl": ["2.25rem", { lineHeight: "2.5rem" }],
        "5xl": ["3rem", { lineHeight: "1" }],
        "6xl": ["3.75rem", { lineHeight: "1" }],
      },
      spacing: {
        "safe-top": "env(safe-area-inset-top)",
        "safe-bottom": "env(safe-area-inset-bottom)",
        "safe-left": "env(safe-area-inset-left)",
        "safe-right": "env(safe-area-inset-right)",
      },
      animation: {
        "fade-in": "fadeIn 0.3s ease-in-out",
        "slide-in": "slideIn 0.3s ease-out",
        "pulse-subtle": "pulseSubtle 2s cubic-bezier(0.4, 0, 0.6, 1) infinite",
        "shimmer": "shimmer 2s infinite",
      },
      keyframes: {
        fadeIn: {
          "0%": { opacity: "0" },
          "100%": { opacity: "1" },
        },
        slideIn: {
          "0%": { transform: "translateY(10px)", opacity: "0" },
          "100%": { transform: "translateY(0)", opacity: "1" },
        },
        pulseSubtle: {
          "0%, 100%": { opacity: "1" },
          "50%": { opacity: "0.8" },
        },
        shimmer: {
          "0%": { backgroundPosition: "-1000px 0" },
          "100%": { backgroundPosition: "1000px 0" },
        },
      },
      backdropBlur: {
        xs: "2px",
      },
      transitionDuration: {
        DEFAULT: "200ms",
      },
    },
  },
  plugins: [
    require("@tailwindcss/typography"),
    require("@tailwindcss/forms"),
  ],
};

export default config;
