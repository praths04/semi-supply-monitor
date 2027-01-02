# Setting up the automated pipeline (one time)

After this, GitHub runs the pipeline on its own computers: a quick check every day, a full
run when Census or the Fed publish a new month, and the report published at
**https://praths04.github.io/semi-supply-monitor/**.

## 1. Push the code

In Terminal, in the project folder:

```
cd ~/Desktop/projects/semi-supply-monitor
source .venv/bin/activate
mkdir -p .github/workflows
mv setup_workflows/tests.yml setup_workflows/pipeline.yml .github/workflows/
rmdir setup_workflows
python -m pytest tests/
git rm --cached reports/2026-10.html reports/latest.html
git add -A
git commit -m "Automation: run_all, GitHub Actions, GitHub Pages"
git push
```

The `mv` line installs the two workflow files (they tell GitHub what to run and when; they
were written to `setup_workflows/` because tools can't write into `.github/workflows/`
directly, so a person installs them). The `git rm --cached` line stops tracking the report pages in the main branch (it does not
delete them from your Mac). From now on the published pages live in the pipeline-data
branch and on the website.

## 2. Put your current data in the `pipeline-data` branch

The automated runs need the history of pulls (for revision checks and detection latency).
This copies your `data/` folder into its own branch, once:

```
cd ~/Desktop/projects/semi-supply-monitor/data
git init
git checkout -b pipeline-data
git add .
git commit -m "Pipeline data: pulls, reviews and tables so far"
git remote add origin https://github.com/praths04/semi-supply-monitor.git
git push -u origin pipeline-data
cd ..
```

`data/.gitignore` leaves out local-only folders (explore, exports, assistant_runs). The
main branch still ignores `data/`, so the two never mix. Nothing in the data contains your
keys or email (checked Jan 1, 2027).

## 3. Add the keys as secrets

On GitHub, open the repository, then **Settings → Secrets and variables → Actions → New
repository secret**. Add three, copying the values from your `.env` file:

| Name | Value |
|---|---|
| `CENSUS_API_KEY` | your Census key |
| `FRED_API_KEY` | your FRED key |
| `SEC_USER_AGENT` | your name and email, exactly as in `.env` |

GitHub encrypts them. Nobody can read them back (not even you; you can only replace them),
and GitHub hides them in the run logs.

## 4. Turn on GitHub Pages

**Settings → Pages → Build and deployment → Source: GitHub Actions.**

## 5. First run

**Actions → Monthly pipeline → Run workflow**, tick **force**, then **Run workflow**. It
takes about 10 minutes (it pulls every source). When it turns green, the report is at
https://praths04.github.io/semi-supply-monitor/.

If a step fails, click the run to see which one and why; GitHub also emails you.

## After setup

- **Nothing to run by hand.** The daily check runs at 15:17 UTC (8:17 in Denver).
- **Getting the latest data on your Mac:** `cd data && git pull && cd ..`
- **Verifying a warning:** edit `reports/verified.yaml` on GitHub (the Verified button on a
  card shows the entry). The report rebuilds within minutes.
- **If a run stops for review:** an issue opens with the exact commands.
- **New warnings:** an issue opens listing them; watchers of the repository get an email.
