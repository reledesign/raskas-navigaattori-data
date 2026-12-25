# Parking Feedback Worker

Small Cloudflare Worker + D1 backend for anonymous heavy-vehicle suitability
votes from the Raskas Navigaattori app.

## Endpoints

### `POST /v1/votes`

Request body:

```json
{
  "itemId": "osm_node_10248420564",
  "vote": "yes",
  "installId": "0f1e2d3c-4b5a-4697-8899-aabbccddeeff"
}
```

- `itemId`: `osm_<type>_<digits>` or `tievelho:<oid>`
- `vote`: `"yes"` or `"no"`
- `installId`: random UUID generated and stored by the app

Response:

```json
{
  "ok": true,
  "yes": 4,
  "no": 1,
  "myVote": "yes"
}
```

The Worker stores only a SHA-256 hash of `installId`. One device has one
editable vote per item. The limit is 30 vote requests per device per hour.

### `GET /v1/votes/summary`

Returns aggregated counts for the data release pipeline:

```json
{
  "schemaVersion": 1,
  "generatedAt": "2027-01-01T03:00:00.000Z",
  "items": [
    { "id": "osm_node_10248420564", "yes": 4, "no": 1 }
  ]
}
```

### `GET /health`

Returns `{ "ok": true }`.

## First-time setup (exact wrangler commands)

Run these commands in the repository root. You need a Cloudflare account and
Node.js/npm installed locally.

```powershell
# 1. Log in to Cloudflare
npx wrangler login

# 2. Create the D1 database
cd feedback-worker
npx wrangler d1 create raskas-parking-feedback
```

Copy the `database_id` printed by `wrangler d1 create` into
`feedback-worker/wrangler.toml` and replace
`REPLACE_WITH_D1_DATABASE_ID`.

```powershell
# 3. Apply the schema to the remote D1 database
npx wrangler d1 execute raskas-parking-feedback --remote --file=schema.sql

# 4. Deploy the Worker
npx wrangler deploy
```

`wrangler deploy` prints the public URL, for example:

```text
https://raskas-parking-feedback.<your-subdomain>.workers.dev
```

## Smoke tests

Replace `$FEEDBACK_URL` with the deployed URL (without a trailing slash).

```powershell
$FEEDBACK_URL = "https://raskas-parking-feedback.<your-subdomain>.workers.dev"

# Health check
Invoke-RestMethod "$FEEDBACK_URL/health"

# Submit a test vote
$body = @{
  itemId = "osm_node_10248420564"
  vote = "yes"
  installId = "00000000-0000-4000-8000-000000000001"
} | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri "$FEEDBACK_URL/v1/votes" `
  -ContentType "application/json" -Body $body

# Fetch the summary used by the release workflow
Invoke-RestMethod "$FEEDBACK_URL/v1/votes/summary"

# Optional: inspect stored votes
npx wrangler d1 execute raskas-parking-feedback --remote --command "SELECT item_id, vote, updated_at FROM votes ORDER BY updated_at DESC LIMIT 20"
```

## Connect the release pipeline

Add the deployed Worker URL as a GitHub Actions repository variable named
`PARKING_FEEDBACK_URL`. You can do it in the GitHub web UI under
**Settings → Secrets and variables → Actions → Variables → New repository
variable**, or with GitHub CLI if installed:

```powershell
gh variable set PARKING_FEEDBACK_URL `
  --repo reledesign/raskas-navigaattori-data `
  --body "https://raskas-parking-feedback.<your-subdomain>.workers.dev"
```

The monthly workflow then fetches `/v1/votes/summary` into
`parking_community_votes.json` before running `merge_parking_data.py`.

In the Flutter app, pass the same URL at build time:

```powershell
flutter build apk --debug `
  --dart-define=PARKING_FEEDBACK_URL=https://raskas-parking-feedback.<your-subdomain>.workers.dev
```

Without `PARKING_FEEDBACK_URL` the app hides the voting buttons and continues
to work normally.

## Local development

```powershell
cd feedback-worker
npx wrangler d1 execute raskas-parking-feedback --local --file=schema.sql
npx wrangler dev
```

`wrangler dev` serves the Worker locally on `http://localhost:8787`.

## Costs

The expected MVP usage fits Cloudflare's free tier (Workers Free: 100,000
requests/day; D1 Free: 5 million rows read/day, 100,000 rows written/day,
5 GB storage).
