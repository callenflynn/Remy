import { defineConfig } from 'astro/config';

// Project Pages: https://callenflynn.github.io/Remy/
// Base path is centralized here; use import.meta.env.BASE_URL in components.
export default defineConfig({
  site: 'https://callenflynn.github.io',
  base: '/Remy',
  output: 'static',
});
