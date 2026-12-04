# Deploy (public demo link)

Live: **https://asha-clinic-mu.vercel.app** (web app), API at **https://16.178.237.181.sslip.io** (`/health`).

| Part | Where | Why there |
|---|---|---|
| Web app (call page, dashboard, Improve) | **Vercel** (free) | Next.js is what Vercel is built for |
| Clinic API + voice agent | **AWS EC2** (Ubuntu, Docker, `--restart always`) behind **Caddy** | The voice agent is a long-running LiveKit worker that holds a connection open for minutes, which Vercel functions can't do. Hugging Face Docker Spaces now need a paid PRO plan, and Render's and Koyeb's free plans have too little memory. |

Keys stay in `.env`: they are copied to the server once (`~/asha.env`, readable only by its owner) and passed to the container at start. They are never in Git or the image.

## API + voice agent on EC2 (about 15 minutes)

1. **Instance**: Ubuntu, a t2.micro/t3.micro is enough (the script adds 2 GB swap). In its **security group**, allow inbound **22** (your IP), **80** and **443** (anywhere). Port 80 is needed for the free certificate.
2. **Key permissions** (Windows; on macOS/Linux use `chmod 400 key.pem`):
   ```
   icacls key.pem /inheritance:r
   icacls key.pem /grant:r "%USERNAME%:(R)"
   ```
3. **Copy your keys and run the setup** from the project folder:
   ```
   scp -i key.pem .env ubuntu@<ip>:~/asha.env
   ssh -i key.pem ubuntu@<ip> "bash -s" < deploy/aws/setup.sh
   ```
   [`deploy/aws/setup.sh`](../deploy/aws/setup.sh) adds 2 GB swap, installs Docker, clones this repo, builds the `Dockerfile`, runs it on `127.0.0.1:7860` with `--restart always` (database in the `asha-data` volume), and installs Caddy with a free Let's Encrypt certificate for `<ip>.sslip.io`. It ends by checking `https://<ip>.sslip.io/health`. It also sets the public-demo limits: calls of 5 minutes at most, 6 new calls per minute per visitor, and browser calls only from `*.vercel.app`.
4. **Check the agent**: `ssh -i key.pem ubuntu@<ip> "sudo docker logs --tail 50 asha"` should show `registered worker` from LiveKit.

**Redeploy** after pushing to `main`: run step 3's `ssh` line again (it pulls, rebuilds and restarts). After changing keys, `scp` the `.env` again first. Use an Elastic IP so the address (and the sslip.io name) survives instance restarts.

## Web app on Vercel

From the `frontend/` folder, with the [Vercel CLI](https://vercel.com/docs/cli):
```
vercel login
vercel link --project asha-clinic
vercel env add NEXT_PUBLIC_API_URL production     # https://<ip>.sslip.io
vercel --prod
```
`vercel --prod` prints the public link. Run it again to redeploy, or connect the Git repository in the Vercel project settings (Root Directory `frontend`) to deploy on every push.

## Notes

- The dashboard asks for the `DASHBOARD_TOKEN` from `.env` once. Share it with the judges, or leave it out of `.env` to keep the dashboard open (it only shows masked demo data).
- The server starts with fresh demo data (`SEED_DEMO_DATA=true`); bookings made in calls are kept in the `asha-data` volume across restarts and rebuilds.
- `.github/workflows/deploy.yml` still deploys to a Hugging Face Space if you set the `HF_TOKEN` secret and `HF_SPACE` variable (needs a PRO plan); without `HF_SPACE` it is skipped.
