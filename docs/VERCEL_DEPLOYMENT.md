# Vercel deployment — two independent projects

Create two Vercel projects from the same reviewed Git repository and release commit.

| Setting | Tenant project | Super Admin project |
|---|---|---|
| Root Directory | `frontend/tenant` | `frontend/super-admin` |
| Framework | Next.js | Next.js |
| Install | `npm ci` (lockfile in selected root) | `npm ci` (lockfile in selected root) |
| Build | `npm run build` | `npm run build` |
| Output | Next.js default | Next.js default |
| Required browser variable | `NEXT_PUBLIC_API_BASE_URL=https://<actual-api-domain>` | Same API origin |
| Domain | `app.<actual-domain>` | `admin.<actual-domain>` |

The angle-bracket values are instructions, not actual deployable hostnames. Use the real API and domains once supplied. Do not set any database, JWT, provider, Telegram, or other server secret in Vercel. `NEXT_PUBLIC_API_BASE_URL` is intentionally public and is embedded at build time. A production build now fails when it is missing, preventing an implicit localhost API endpoint.

Set the Production value of `NEXT_PUBLIC_API_BASE_URL` separately in both projects. Because this deployment uses no staging API, disable Preview deployments until a non-production API exists; never point Preview at production data. Use project-level root directory and framework detection; do not set the root to the repository root. Keep each project lockfile synchronized with its package manifest.

After configuring actual domains, verify direct route loads and refresh for all application pages, back/forward navigation, login/refresh/logout, cookie requests to the API, browser console/network, and that generated `/_next/static/` chunks contain no `localhost:8000`. Production deployment has not yet been made or verified.
