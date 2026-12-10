# Publish the web dashboard (free)

The `web/` folder is plain static files: no build step.

**Cloudflare Pages** (recommended): Workers & Pages > Create > Pages > Connect to Git > pick this repo. Build command: *(empty)*. Output directory: `web`.

**Vercel**: Import the repo, Framework *Other*, Output Directory `web`.

**Netlify**: Publish directory `web`, no build command.

**Firebase Hosting** (static files only, no card needed): `firebase deploy --only hosting` serves `web/` (see `firebase.json`).

Edit `web/config.js` first. Only the *anon* key goes there, never the service key.
