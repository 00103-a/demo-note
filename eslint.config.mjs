import tseslint from 'typescript-eslint'
export default tseslint.config(
  { ignores: ['poc/**', 'node_modules/**', 'dist/**', 'src-tauri/**', 'backend/**'] },
  ...tseslint.configs.recommended,
  { files: ['**/*.{ts,tsx}'], languageOptions: { globals: { window: 'readonly', document: 'readonly', crypto: 'readonly', setTimeout: 'readonly', clearTimeout: 'readonly' } } },
)
