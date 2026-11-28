# Pixel Studio profile — setup

1. Create a **public** repository named exactly `FarahBaraket-03` (your username).
   GitHub shows its README.md on your profile.
2. Copy everything from this folder into it (keep the `.github` folder) and push to `main`.
3. Repo **Settings → Actions → General → Workflow permissions** → choose
   **Read and write permissions** → Save.
4. **Actions** tab → *Update pixel profile* → **Run workflow**.
   After ~1 minute the README shows your real data. It then refreshes every 3 hours.

## Customize
Edit `profile.config.json`:
- `tagline`, `school`, `location` (name, latitude, longitude, timezone)
- `projects`: repo names shown as cards (empty list = your pinned repos)
- `links`: fill `linkedin`, `portfolio`, `email` to show them under the room

Edit `README.template.md` for the layout. Don't edit `README.md` by hand:
the workflow overwrites it.

## Optional: count private contributions
Create a classic token with the `read:user` scope and add it as the repository
secret `GH_STATS_TOKEN`. Without it, only public activity is counted.
Commit messages on the monitor always come from public repos only.

## Preview locally
    python scripts/generate.py --demo                      # sample data
    python scripts/generate.py --demo --weather rain --night
    GITHUB_TOKEN=ghp_xxx python scripts/generate.py        # your real data

Weather comes from Open-Meteo (no key needed). The pixel font is Silkscreen
(SIL Open Font License), embedded in the SVGs.
