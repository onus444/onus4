onus4



how to run the system



1\.

open two windows of 'Windows PowerShell'



2\. paste this in both and press 'Enter'

**cd \\Users\\ayepl\\Documents\\onus4**



3\. paste this in both and press 'Enter'

**.\\.venv\\Scripts\\Activate.ps1**



4\. paste this in ONE OF THEM and press 'Enter'

**python cli.py run**



5.paste this in the other one and press 'Enter'

**$env:ONUS4\_DASHBOARD\_PORT="8081"; python -m dashboard** 



go here in any browser to see dashboard

**http://127.0.0.1:8081/mlb/live**



**make sure tailscale is connected**

\-----------------------------------------------------

cd C:\\Users\\ayepl\\Documents\\parlay-bay



npm run dev



http://localhost:3000/





git checkout main

git pull origin main

git log --oneline -3



git add output\_feed/CONTRACT.md output\_feed/feed.example.json

git commit -m "update engine contract and feed"

git push origin main



\--------------------------------------------------------------

python cli.py wipe-niche --niche mlb --yes



python scripts/export\_mlb\_training.py



python scripts/probe\_mlb\_data.py





git add .

git commit -m "push name"

git push -u origin main



git checkout main

git fetch origin

git merge origin/claude/branch-name

git push origin main



════════════════════════════════════════════════

&#x20; PARLAY BAKERY — START-UP CHECKLIST

&#x20; (do these in order every time you restart the PC)

════════════════════════════════════════════════



A) START THE ENGINE

&#x20;  - Start your onus4 engine + dashboard the way you

&#x20;    normally do, so it's scanning today's games.

&#x20;  - (The feed in step B reads from the engine's data.)



B) START THE FEED  (PowerShell window #1)

&#x20;  1. Open PowerShell.

&#x20;  2. cd C:\\Users\\ayepl\\Documents\\onus4

&#x20;  3. $env:OUTPUT\_FEED\_API\_KEY="17087f7b3416f60269d04b5a6ba4a4d90bdb5097ee9cadc1"

&#x20;  4. python -m output\_feed --memory onus4\_memory.sqlite --port 8090

&#x20;  5. LEAVE THIS WINDOW OPEN.

&#x20;  ✔ Check: open http://localhost:8090/health — should

&#x20;    show "n\_games" bigger than 0.



C) START THE TUNNEL  (PowerShell window #2 — a NEW one)

&#x20;  1. Open a second PowerShell window.

&#x20;  2. cloudflared tunnel --url http://localhost:8090

&#x20;  3. Copy the new  https://SOMETHING.trycloudflare.com  address it prints.

&#x20;  4. LEAVE THIS WINDOW OPEN.



D) POINT THE SITE AT THE NEW ADDRESS  (in Vercel)

&#x20;  1. Vercel → parlay-bay → Environment Variables.

&#x20;  2. Edit  FEED\_BASE\_URL  → paste the NEW trycloudflare

&#x20;     address from step C3 (no slash at the end) → Save.

&#x20;  3. Vercel → Deployments → ⋯ → Redeploy. Wait for green.

&#x20;  4. Open parlay-bay.vercel.app — live games should show.



TO SHUT DOWN: just close the two PowerShell windows.

════════════════════════════════════════════════

