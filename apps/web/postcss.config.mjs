// PostCSS settings for the web app. PostCSS turns the Tailwind CSS classes into
// real CSS during the build. The only plugin here is the Tailwind v4 plugin.
const config = {
  plugins: {
    "@tailwindcss/postcss": {},
  },
};

export default config;
