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

