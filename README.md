\# Cryptolab (frontend)



Cryptolab is a lightweight Flask frontend that \*\*renders precomputed market/risk outputs\*\* (JSON + PNG).

It does \*\*not\*\* run heavy calculations. All analytics/ML pipelines live in a separate private repository.



\## What it does

\- Serves a web UI (Flask templates)

\- Reads ready-to-display artifacts:

&nbsp; - `data/` (JSON payloads)

&nbsp; - `static/` (images/plots)

\- Provides a clean separation between:

&nbsp; - \*\*compute\*\* (private pipeline repo)

&nbsp; - \*\*presentation\*\* (this public repo)



\## What it does NOT do

\- No model training / ML compute

\- No secret keys / API tokens

\- No scheduled jobs (cron/systemd live on the server side in the pipeline repo)



\## Local run (dev)

Create and activate a virtualenv, install deps and run Flask:



```bash

python -m venv .venv

\# Windows:

.venv\\Scripts\\activate

pip install -r requirements.txt

python app.py



