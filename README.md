# ¡Joaquín cumple 1 año! 🎂

A small single-page site for Joaquín's 1st birthday party. Guests open it from a WhatsApp link, with no account or login. They can:

- see the party info and a countdown;
- RSVP ("¿Vienes?");
- sign up for activities.

**Stack:** a Python Worker on Cloudflare, plus a Cloudflare D1 database (SQLite). The frontend is one static `public/index.html` with no build step. Everything runs on the free plan.

```
public/index.html        the whole frontend (inline CSS + vanilla JS, all text in Spanish)
src/entry.py             the Worker: /api/* routing, party-code check, D1 queries
src/logic.py             pure logic: validation, teams, capacity, totals, seed data
schema.sql               D1 schema (safe to re-run)
wrangler.jsonc           Worker config: D1 binding, static assets, party details (vars)
tests/test_logic.py      pytest unit tests for logic.py
tests/smoke_api.py       end-to-end API test against a running site (local or live)
.github/workflows/deploy.yml   auto-deploy on push to main
```

Only `/api/*` runs Python (`assets.run_worker_first` in `wrangler.jsonc`). Everything else is served as static files by Workers Static Assets.

## How it works

- **Party code.** A shared code is stored as the secret `PARTY_CODE`.
  - The page sends it in the `X-Party-Code` header on every request.
  - If the code is wrong, the API answers `401` and the page asks for it again. The page remembers the code in `localStorage`.
  - If the secret is not set, the site is open to anyone with the link.
  - The code is not case-sensitive.
- **Admin code.** A second secret, `ADMIN_CODE`, is for the organizers. Enter it with "🔑 Acceso administrador" at the bottom of the page. With it you can:
  - create, edit and delete activities (the "＋ Nueva actividad" button and ✏️ 🗑️ on each card);
  - add anyone to an activity ("＋ Añadir persona" on each card), and tap a name to rename that person or move them to another team, slot, category or item (capacity still applies);
  - remove anyone from an activity, delete RSVPs, and edit or clear guests' messages (✏️ under each message);
  - balance teams, draw tournament brackets, and change or undo results;
  - edit the party texts (welcome, date, time, place, address, map link) with "✏️ Editar información";
  - post, edit and delete announcements ("📢 Avisos").
  "Salir" (top of the page) goes back to the guest code. The API enforces all of this (`403` for guests).
- **Guests** (party code) can RSVP, sign up, vote, join teams, mark treasure letters, challenge people and record results. They can only remove their **own** name. Names are not accounts, so this is an honor system: the admin can always fix things. A phone can sign up several people (e.g. your kids) with "＋ Apuntar a otra persona", then pick who you're signing up.
- **Party details** (date, address, welcome message) are only returned by `GET /api/state`, behind the code. They never appear in the public HTML or in the WhatsApp link preview. Texts edited by the admin are stored in D1 (`meta` table) and override the `vars`/secrets; leaving a field empty goes back to the default.
- **Activities have 7 types:**
  - **Lista:** a sign-up list, with an optional maximum.
  - **Equipos:** teams, with "Elígeme un equipo 🎲" and "Equilibrar equipos" (admin). Optionally **mixed**: list groups such as "Jóvenes, Mayores". Each player picks a group when joining, and auto-pick and balancing spread every group evenly over the teams.
  - **Votación:** a vote. One vote per name; voting again changes it.
  - **Turnos:** time slots with a capacity.
  - **Quién trae qué:** items to bring. Each item has one claimer.
  - **Campeonato:** categories (e.g. Niños, Mayores), one category per person. The admin draws a single-elimination bracket per category (byes when the number isn't a power of 2). Anyone records a winner, who moves to the next round; only the admin can change or undo a result.
  - **Desafíos:** players sign up and challenge each other 1 vs 1. Anyone records the winner; a ranking (wins, then fewest losses) updates live.
- **The party's activities** are seeded on first use: Partido Padres e Hijos (fútbol 7), Búsqueda del tesoro J-O-A-Q-U-I-N (a simple sign-up list for the kids), Vóley mixto (jóvenes y mayores), Campeonato de Futbolín (niños y mayores) and Desafíos de Ping-pong. Edit them from admin mode.
- **All rules are enforced server-side:**
  - Inputs are validated and trimmed in `logic.py`.
  - Capacity is checked and the insert is done in one SQL statement, so two guests can't take the last spot at the same time.
  - "One per name" and "one claimer per item" come from a `UNIQUE` column (`signups.uniq_key`).
  - All SQL is parameterized.
- **Names** are matched case-insensitively ("ana" = "Ana").
- **Seed data and upgrades.** On the first request, the party's activities are inserted once. A database from the first version is upgraded in place on the first request (tables rebuilt with their data, see `ensure_schema` in `src/entry.py`), and its old example activities are removed if nobody had signed up to them.
- **Auto-refresh.** The page refreshes every 20 s, but only while the tab is visible and nobody is typing or has a form open. It also refreshes right after every action.

## Local development

You need [uv](https://docs.astral.sh/uv/) and [Node.js](https://nodejs.org/) (pywrangler uses Node to run wrangler). Run these from the project folder in PowerShell:

```powershell
uv sync
```
```powershell
Copy-Item .dev.vars.example .dev.vars
```
```powershell
uv run pywrangler d1 execute joaquin-cumple --local --file=schema.sql
```
```powershell
uv run pywrangler dev
```

Open http://localhost:8787 and enter the code **prueba**, which comes from `.dev.vars`. For admin mode use **admin** (`ADMIN_CODE` in `.dev.vars`).

Tests:

```powershell
uv run pytest
```
```powershell
uv run python tests/smoke_api.py http://localhost:8787 prueba admin
```

The smoke test (with the dev server running) covers every flow and cleans up its own activities:
- wrong code → 401, and validation errors;
- creating each activity type;
- teams: join, switch with confirmation, auto-pick, team full, balance;
- votes: vote and change vote;
- slots until full;
- items: claim, release and double claim;
- RSVP: create and update by name, totals, and admin delete;
- guests can't manage (403), and can only remove their own name;
- admin adds people, renames them and moves them between teams/slots/categories, and edits messages;
- mixed teams, tournament (draw, byes, results, undo) and challenges (ranking);
- party texts and announcements;
- editing and deleting activities.

To start the local database from scratch, delete the `.wrangler/state` folder, then apply the schema again.

### With Docker (optional)

If you'd rather not install uv and Node, run the same dev server in Docker. You only need Docker Desktop:

```powershell
Copy-Item .dev.vars.example .dev.vars
```
```powershell
docker compose up --build
```

Open http://localhost:8787 (code **prueba**). The schema is applied on every start (it is idempotent), and the local database is kept in the `wrangler-state` volume. After changing code, stop with Ctrl+C and run `docker compose up --build` again. To reset the database:

```powershell
docker compose down -v
```

Docker is only for local development. Deploying is unchanged (GitHub Actions or `uv run pywrangler deploy`); Cloudflare runs the Worker itself, not this image.

## Changing the party details

Edit `vars` in `wrangler.jsonc`, then commit and push (or deploy):

| var | example |
|---|---|
| `PARTY_DATE_TEXT` | `Sábado 20 de marzo` |
| `PARTY_TIME_TEXT` | `17:00` |
| `PARTY_START_ISO` | `2027-03-20T17:00:00+01:00` (drives the countdown; include the time zone) |
| `PARTY_PLACE` | `Casa de los abuelos` |
| `PARTY_WELCOME` | the welcome text |

The street address and map link are **secrets**, so they stay out of git:

```powershell
uv run pywrangler secret put PARTY_ADDRESS
```
```powershell
uv run pywrangler secret put PARTY_MAP_URL
```

`PARTY_MAP_URL` must start with `https://`. Locally, both live in `.dev.vars`.

## Deploying (first time)

1. Create a free Cloudflare account at https://dash.cloudflare.com/sign-up. No credit card is needed for Workers and D1 on the free plan.
2. Log in from this folder. This opens the browser:
   ```powershell
   uv run pywrangler login
   ```
3. Create the database:
   ```powershell
   uv run pywrangler d1 create joaquin-cumple
   ```
   Copy the printed `database_id` into `wrangler.jsonc` in place of `00000000-…`.
4. Apply the schema to the remote database:
   ```powershell
   uv run pywrangler d1 execute joaquin-cumple --remote --file=schema.sql
   ```
5. Set the secrets. Each command asks you to type the value:
   ```powershell
   uv run pywrangler secret put PARTY_CODE
   ```
   ```powershell
   uv run pywrangler secret put ADMIN_CODE
   ```
   Then do the same for `PARTY_ADDRESS` and `PARTY_MAP_URL`. Use a different, harder code for `ADMIN_CODE` and don't share it in the WhatsApp group.
6. Deploy:
   ```powershell
   uv run pywrangler deploy
   ```
   The first time, wrangler asks you to pick your `workers.dev` subdomain. The site will then be at `https://joaquin-cumple.<subdomain>.workers.dev`.
7. Smoke-test the live site. `--no-rsvp` is used because RSVPs can't be deleted through the API:
   ```powershell
   uv run python tests/smoke_api.py https://joaquin-cumple.<subdomain>.workers.dev <code> <admin code> --no-rsvp
   ```

## Automatic deploys from GitHub

Cloudflare Workers Builds doesn't document support for Python Workers (uv/pywrangler), so this repo uses a GitHub Actions workflow instead: `.github/workflows/deploy.yml`. On every push to `main` it does four things:
1. installs the tools;
2. runs pytest;
3. applies `schema.sql` (idempotent);
4. runs `pywrangler deploy`.

Setup:

1. Create an API token in the Cloudflare dashboard → *My Profile* → *API Tokens* → *Create Token*:
   - Start from the template **"Edit Cloudflare Workers"**. It includes Account › Workers Scripts › Edit and the other permissions it needs.
   - **Add** Account › **D1** › **Edit**. The schema step needs it.
   - Account Resources: only your account. Zone Resources: all zones, or none if you have no domains.
2. Find your **Account ID** on the dashboard (Workers & Pages → right sidebar, or run `uv run pywrangler whoami`).
3. In GitHub → repo → *Settings* → *Secrets and variables* → *Actions*, add these two repository secrets:
   - `CLOUDFLARE_API_TOKEN`
   - `CLOUDFLARE_ACCOUNT_ID`

Secrets set with `wrangler secret put` stay set across deploys. `vars` are taken from `wrangler.jsonc` on every deploy.

## Custom domain (optional, not set up)

1. The domain must use Cloudflare DNS: add it to your Cloudflare account and change the nameservers at your registrar to the two Cloudflare gives you.
2. **Before switching nameservers**, check that every existing DNS record was copied into Cloudflare, especially **MX** and email **TXT** records (SPF, DKIM, DMARC). Otherwise email for the domain stops working.
3. When the domain is active, go to Workers & Pages → `joaquin-cumple` → **Settings → Domains & Routes → Add → Custom domain**, and enter e.g. `cumple.example.com`. Cloudflare creates the DNS record and the certificate.

## Maintenance

**Change the party code.** Guests are then asked for the new code.
```powershell
uv run pywrangler secret put PARTY_CODE
```
To make the site open to anyone with the link, remove the code:
```powershell
uv run pywrangler secret delete PARTY_CODE
```

**Live logs.** Errors are printed with a traceback.
```powershell
uv run pywrangler tail
```

**Query the data:**
```powershell
uv run pywrangler d1 execute joaquin-cumple --remote --command "SELECT name, adults, kids, status, message FROM rsvps ORDER BY name"
```
```powershell
uv run pywrangler d1 execute joaquin-cumple --remote --command "SELECT a.title, o.label, s.name FROM signups s JOIN activities a ON a.id = s.activity_id LEFT JOIN options o ON o.id = s.option_id ORDER BY a.id, o.sort_order"
```
To remove the RSVPs created by the local smoke test:
```powershell
uv run pywrangler d1 execute joaquin-cumple --local --command "DELETE FROM rsvps WHERE name_key LIKE 'smoke test%'"
```

**Export a backup:**
```powershell
uv run pywrangler d1 export joaquin-cumple --remote --output=backup.sql
```

**Restore with D1 Time Travel.** Any minute in the last 7 days on the free plan:
```powershell
uv run pywrangler d1 time-travel info joaquin-cumple
```
```powershell
uv run pywrangler d1 time-travel restore joaquin-cumple --timestamp=2027-03-20T18:30:00Z
```

**Re-seed the examples.** This deletes all activities and sign-ups but keeps RSVPs:
```powershell
uv run pywrangler d1 execute joaquin-cumple --remote --command "DELETE FROM signups; DELETE FROM options; DELETE FROM activities; DELETE FROM meta;"
```

**Delete everything after the party.** Export a backup first if you want the messages.
```powershell
uv run pywrangler delete
```
```powershell
uv run pywrangler d1 delete joaquin-cumple
```
Then delete the API token in the Cloudflare dashboard, and the two secrets in GitHub (or disable the workflow).

## Free-plan limits (plenty for a party)

- **Workers:** 100,000 requests/day.
- **D1:** 5 million rows read/day and 100,000 rows written/day.

Each page refresh is one request that reads every row once (about 100 rows). So 50 guests with the page open for an hour use about 1 million reads.
