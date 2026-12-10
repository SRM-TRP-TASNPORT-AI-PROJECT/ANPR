# Cloud setup (free, no card needed)

1. Create a free project at supabase.com. Pick the region nearest you (Mumbai or Singapore).
2. **SQL Editor** > New query > paste `supabase/schema.sql` > Run. This creates the `events` table, a private `plate-crops` bucket and read-only access for signed-in users.
3. **Authentication > Users > Add user**: create one login per person who may view the log (turn off "Auto confirm" only if you want email checks). Then **Authentication > Providers > Email**: switch **off** "Allow new users to sign up" so nobody else can self-register.
4. **Project Settings > API**: copy the *Project URL* and the *service_role* key.
5. In the desktop app: **Settings > Cloud sync**: paste both, tick *Copy confirmed reads to the cloud*, press **Test connection**, then Save. The service key stays on the gate PC.
6. For the website: put the Project URL and the **anon public** key in `web/config.js` (these two are safe to publish; row-level security allows read-only for signed-in users).
7. Deploy `web/` (see `docs/WEB_DEPLOY.md`).

Free-tier notes: projects pause after about a week with no activity; the app pings Supabase daily to prevent this. 500 MB database and 1 GB storage are plenty for roughly 100k events with crops; set *Keep records for* in Settings to cap local disk.
