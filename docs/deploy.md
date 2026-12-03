# Deploy from GitHub (public demo link)

Everything deploys from this GitHub repository on every push to `main`:

| Part | Where | Why there | How it deploys |
|---|---|---|---|
| Web app (call page, dashboard, Improve) | **Vercel** (free) | Next.js is what Vercel is built for | Vercel's GitHub integration builds `frontend/` on every push |
| Clinic API + voice agent | **Hugging Face Spaces**, Docker (free: 2 vCPU, 16 GB RAM) | The voice agent is a long-running LiveKit worker that holds a connection open and runs a call for minutes. Vercel functions stop after a few seconds and can't keep a database file, so they can't host it. Render's and Koyeb's free plans have 512 MB, too little for the agent. | `.github/workflows/deploy.yml` uploads the code and the keys to the Space; the Space builds the `Dockerfile` |

The keys live in GitHub secrets and are copied to the Space's secret settings. They are never in the code or the image.

## One-time setup (about 15 minutes)

1. **Hugging Face**: sign up at [huggingface.co](https://huggingface.co/join). Create a token at [huggingface.co/settings/tokens](https://huggingface.co/settings/tokens): **Create new token**, type **Write**, copy it.
2. **GitHub settings** for the repository (**Settings > Secrets and variables > Actions**):
   - **Secrets** tab, **New repository secret**: `HF_TOKEN` = the token from step 1.
   - **Variables** tab, **New repository variable**: `HF_SPACE` = `<your-hf-username>/asha-clinic`.
3. **Copy your keys to GitHub** from a terminal in the project folder, with the GitHub CLI ([cli.github.com](https://cli.github.com), then `gh auth login`):
   ```
   python scripts/github_secrets.py
   ```
   It copies only the keys the server needs, never prints them, gives the server its own `AGENT_API_KEY` and `DATA_ENCRYPTION_SECRET`, and creates a `DASHBOARD_TOKEN` if you don't have one (it shows that one once, so you can give it to the judges).
4. **Deploy the API and agent**: GitHub, **Actions > Deploy > Run workflow** (or push any commit). When it finishes, the Space builds for about 5 minutes at `https://huggingface.co/spaces/<your-hf-username>/asha-clinic`. The API is then at `https://<your-hf-username>-asha-clinic.hf.space` (check `/health`).
5. **Vercel**: sign up with GitHub at [vercel.com](https://vercel.com/signup), **Add New > Project**, import this repository, and set:
   - **Root Directory**: `frontend`
   - **Environment Variable**: `NEXT_PUBLIC_API_URL` = `https://<your-hf-username>-asha-clinic.hf.space`
   - **Deploy**. Your public link is the `https://<project>.vercel.app` address Vercel shows.

From then on, every push to `main` redeploys both. The local setup (`scripts/dev.ps1`) is unchanged and keeps working.

## Notes

- The API accepts browser calls from any `*.vercel.app` address (`FRONTEND_ORIGIN_REGEX`), so Vercel preview links work too.
- The dashboard asks for the `DASHBOARD_TOKEN` once. Share it with the judges, or leave it out of GitHub secrets to keep the dashboard open (it only shows masked demo data).
- Public calls are limited to 5 minutes each and 6 new calls per minute per visitor, to protect your free-tier quotas.
- The Space restarts with fresh demo data after a rebuild; free Spaces sleep after 48 hours without visits and wake on the next one (about a minute).
- If the Space can't reach LiveKit (agent log shows connection errors), the same `Dockerfile` runs unchanged on Railway or Render's paid plan: point it at the repo and add the same secrets.
