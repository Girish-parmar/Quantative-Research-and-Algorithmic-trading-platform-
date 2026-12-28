import react from "@vitejs/plugin-react";
import { readFileSync } from "node:fs";
import { defineConfig } from "vite";

/** The API. In the containers Caddy does the same, see infra/Dockerfile.frontend. */
const proxy = { "/api": { target: process.env.API_ADDRESS ?? "http://127.0.0.1:8000", ws: true } };

/** The browser runs only our own files and talks only to our own address. Keep equal to Dockerfile.frontend. */
const headers = {
  "Content-Security-Policy":
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; font-src 'self'; connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
  "Referrer-Policy": "no-referrer",
  "X-Content-Type-Options": "nosniff",
};

/** Only for the release tests: a folder with a made-up certificate, because Safari keeps the login only with HTTPS. */
const folder = process.env.E2E_CERTIFICATE;
const safe = folder ? { https: { key: readFileSync(`${folder}/key.pem`), cert: readFileSync(`${folder}/cert.pem`) } } : {};

export default defineConfig({
  plugins: [react()],
  build: { assetsInlineLimit: 0 },
  server: { port: 5173, strictPort: true, proxy },
  preview: { port: 4173, strictPort: true, proxy, headers, ...safe },
});
