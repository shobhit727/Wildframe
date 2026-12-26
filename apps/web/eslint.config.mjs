import next from "eslint-config-next";
import jsxA11y from "eslint-plugin-jsx-a11y";
import tseslint from "typescript-eslint";

// Strict on purpose: warnings fail (`--max-warnings 0` in package.json).
// Findings that existed when a rule was turned on are recorded in
// eslint-suppressions.json; new ones fail. tests/contract/test_lint_policy.py
// holds this file and that list in place.
const config = [
  {
    ignores: [
      "node_modules/**",
      ".next/**",
      "out/**",
      "dist/**",
      "coverage/**",
      "playwright-report/**",
      "test-results/**",
      "next-env.d.ts",
    ],
  },
  ...next,
  // The plugins themselves are registered by eslint-config-next.
  { files: ["**/*.{js,jsx,mjs,ts,tsx}"], rules: jsxA11y.flatConfigs.recommended.rules },
  ...tseslint.configs.strictTypeChecked.map((entry) => ({ ...entry, files: ["**/*.{ts,tsx}"] })),
  {
    files: ["**/*.{ts,tsx}"],
    languageOptions: {
      parserOptions: {
        projectService: { allowDefaultProject: ["instrumentation.ts", "playwright*.ts", "tailwind.config.ts", "vitest.*.ts"] },
        tsconfigRootDir: import.meta.dirname,
      },
    },
    rules: {
      "@typescript-eslint/no-floating-promises": "error",
      "@typescript-eslint/no-misused-promises": "error",
      "@typescript-eslint/no-unused-vars": "error",
      "@typescript-eslint/switch-exhaustiveness-check": "error",
    },
  },
  {
    rules: {
      "react-hooks/rules-of-hooks": "error",
      "react-hooks/exhaustive-deps": "error",
      "no-console": ["error", { allow: ["error", "warn"] }],
      eqeqeq: "error",
      "@next/next/no-img-element": "error",
      "no-eval": "error",
      "no-implied-eval": "error",
    },
  },
];

export default config;
