# Database Insight AI frontend

React + TypeScript interface for tenant-scoped data source selection, schema inspection, natural-language queries, chart previews, and CSV export.

## Local development

1. Copy `.env.example` to `.env.local`.
2. Start the FastAPI backend at `http://127.0.0.1:8000`.
3. Configure an active data source and active local user in the platform database.
4. Run `npm install`, then `npm run dev`.
5. Enter the active local user's UUID in the left panel. The Vite proxy forwards `/api/v1` to the backend.

## Microsoft Entra

Set `VITE_AUTH_MODE=entra`, `VITE_ENTRA_CLIENT_ID`, `VITE_ENTRA_DIRECTORY_TENANT_ID`, and `VITE_ENTRA_API_SCOPE`. Register the SPA redirect URI and expose the delegated API scope in the Entra application registrations. The backend separately requires `ENTRA_DIRECTORY_TENANT_ID`, `ENTRA_API_AUDIENCE`, and the matching delegated scope.

## Build

Build the frontend with the same environment as the backend. The build mode sets the environment badge and defaults authentication safely: local uses development identity; staging, UAT, and production require Microsoft Entra.

```powershell
npm run build -- --mode development
npm run build -- --mode staging
npm run build -- --mode uat
npm run build -- --mode production
```

Copy `.env.staging.example`, `.env.uat.example`, or `.env.production.example` to the matching `.env.<mode>.local` file and fill in the public Entra SPA values for that deployment. Vite embeds these public IDs and scopes in the static bundle; never put passwords, API keys, or other secrets in `VITE_*` settings. `npm run build` performs TypeScript checking and creates the default production build in `dist/`.
