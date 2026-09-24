# Torrent search — design

Date: 2026-09-24 · Status: approved in conversation, awaiting written review

## 1. Intent

Let authorized users find torrents from inside the bot as an **extra option** next to
sending a torrent directly:
pick a category, type a query, browse paginated results, open a result's details,
and download it through the existing pipeline (check → confirm → download → send →
cleanup). Search is powered by the community's qBittorrent search plugins
(<https://github.com/qbittorrent/search-plugins/wiki/Unofficial-search-plugins>).

Success looks like: a search returns merged results from the working sites within
~15 s, choosing one downloads it exactly like a pasted link, and no plugin code can
reach the bot's secrets, session or downloads. Sending a magnet link, a `.torrent`
link or a `.torrent` file keeps working exactly as today.

## 2. Decisions (from the conversation)

| Topic | Decision |
|---|---|
| Sites | All **public-site** plugins from the wiki that work. Private trackers are out. |
| Safety | Plugins run in a **separate, secret-free container**; pinned, reviewed copies only. |
| Scope of a search | User picks a **category first**; "🤷 Not sure" searches all enabled sites. |
| Per-site time limit | 15 s, for searches and for resolving a result's link. |
| Adult sites | Own **Adult** category, admin can toggle it for everyone, **on by default**. When on, "Not sure" includes them too. |
| Tapping a result | **Details card** (site-reported data) with Download / Back / Cancel. |
| Download | Hands the magnet / .torrent to the **existing** job pipeline unchanged. |
| Too large | "This is too large to download on this server" — **never reveal storage size** — with **Back to results** and **Main menu**. Applies to the existing pasted-link message too. |
| Languages | English and Persian for every new string. |
| Direct input | Pasting a magnet / `.torrent` link or sending a `.torrent` file is **unchanged**; search is a side option. |
| Plugin alerts | Admin is messaged when a plugin **starts failing**, **recovers**, or has an **update available** upstream — once per change. Updates are still applied only via `make plugins-update`. |
| Result details | Card shows site-reported data plus a **link to the torrent's page on the origin site** when the plugin provides one. No scraping. |
| History | **Downloads** (re-download) and **searches** (re-run), **only visible to that user**, last **50 downloads / 20 searches**, entries older than **30 days** deleted; users can clear their own. |

## 3. Safety review summary (2026-09-24)

- 105 plugin links listed; 98 downloaded (7 return 404). Static AST scan of all 98
  found **no malicious code**. The four suspicious-looking cases were benign: an
  embedded `.ico` icon (zamundarip), site-side magnet de-obfuscation (elitetorrent),
  loading qBittorrent's own `nova2.py` (rutracker), a UDP tracker scrape (fitgirl).
- Risks that shape the design:
  1. Plugins are fetched from authors' repos and can change at any time → the bot
     only runs **pinned copies with recorded checksums**.
  2. A plugin is arbitrary Python → it must never share a process, filesystem or
     environment with the bot's token, API hash, Telegram session or downloads.
  3. Many plugins break when sites change → automatic **health checks**.
- 2 plugins can't run (yggapi syntax error, bakabt Python 2). From the server,
  60 of 97 sites answered; 43 of those are public-site plugins (37 distinct sites).

## 4. Architecture

```
bot container (holds all secrets)            search container (no secrets)
────────────────────────────────             ─────────────────────────────
menus, sessions, admin controls   ── HTTP ─▶ GET  /plugins
search client (httpx)             ◀─ JSON ── POST /search   {category, query, plugins}
Download → jobs.submit(...)                  POST /resolve  {plugin, link}
                                             POST /healthcheck
                                             each plugin = own subprocess, 15 s limit
```

### 4.1 Search container (`search/`)

- Small async HTTP service (aiohttp), Python 3.12, its own Dockerfile/image.
- **Isolation (compose):** no `env_file`, no `./data` mount, no published ports,
  `read_only`, `tmpfs /tmp`, `cap_drop: [ALL]`, `no-new-privileges`, non-root uid
  (10002, different from the bot's), `mem_limit` 512m, `pids_limit` 256.
- **Networks:** `search-internal` (`internal: true`, shared with the bot, no internet)
  for the API; `search-egress` for the plugins' outbound web access. The bot keeps its
  existing default network.
- **Plugin execution:** for each plugin in a request, spawn
  `python -m search.runner <plugin> <category> <query>` with:
  an empty environment (only `PATH`, `HOME=/tmp`), `cwd` a fresh temp dir,
  `RLIMIT_AS` 256 MB, `RLIMIT_CPU` 20 s, wall-clock kill at 15 s, stdout capped at
  1 MB, stderr logged (truncated). All plugins of a search run concurrently.
- **Output protocol:** our own `novaprinter.prettyPrinter` writes one JSON object
  per line; the service validates every field (types, lengths, `link` must be
  `magnet:` or `http(s)://`, numbers non-negative, strings trimmed to 300 chars)
  and drops invalid lines. Max 200 results per plugin.
- **Merge:** de-duplicate by info hash (from magnet) or by normalized name + size;
  keep the entry with most seeders; sort by seeders desc; cap at 100.
- **Resolve:** results whose link isn't a magnet or direct `.torrent` URL call the
  plugin's `download_torrent()` in the same sandboxed way; the service returns a
  magnet or the `.torrent` bytes (base64, ≤ 5 MB).
- **Health check:** at startup and every 24 h, run a test query per plugin (query
  from the manifest). Healthy = exits in time with ≥ 1 valid result. `/plugins`
  reports status, last check time and last error. Unhealthy plugins are skipped.
- **Update check:** once a day, fetch each plugin's pinned source URL (from the
  manifest, never user input) and compare its sha256 with the pinned one;
  `/plugins` reports `update_available`. Nothing is downloaded into use.
- **Stateless** apart from the in-memory health/update cache; which plugins are
  enabled and whether Adult is on come from the bot with each request.

### 4.2 Plugins (`search/plugins/`)

- One `.py` per plugin plus `manifest.json`: file, display name, site, source URL,
  fetch date, **sha256**, categories (from the plugin's `supported_categories`),
  `adult` flag, health-check query, and license/author as found in the file.
- The service **refuses to load a file whose sha256 doesn't match** the manifest.
- Only the public-site plugins that parse and whose site answered are included;
  when two plugins cover the same site, the maintained one is kept.
- Needed third-party libraries are pinned in the search image only:
  `requests`, `beautifulsoup4`, `lxml`, `PySocks`.
- qBittorrent's `helpers.py` and our replacement `novaprinter.py` are vendored.
- Original author/license headers are kept intact in every vendored file.

### 4.3 Updating plugins (`make plugins-update`)

Fetch each plugin's source URL → run the static safety scan (same rules as §3) →
print the diff against the pinned copy → on confirmation, write the file and new
sha256 into the manifest. Nothing is ever updated automatically.

### 4.4 Bot side

- `src/ttt/search/client.py` — httpx client for the API (timeouts slightly above
  the per-plugin limit; "unavailable" on any connection error).
- `src/ttt/search/session.py` — per-user search sessions in memory: id, category,
  query, results (≤ 100), page, message id, last activity. One per user; expire
  after 10 min idle (messages deleted).
- `src/ttt/search/menu.py` — Telegram handlers for the flow in §5 and admin §6.
- Callback data: `s:<session>:<action>[:<arg>]` (≤ 64 bytes).
- Admin settings in SQLite `settings`: `search_disabled_plugins` (JSON list),
  `search_adult_enabled` (default `1`), `search_plugin_states` (last notified
  status per plugin, so alerts survive restarts without repeating).
- `src/ttt/search/alerts.py` — every 30 min, read `/plugins`, compare with
  `search_plugin_states`, and message the admin (in the admin's language) about each
  change: ⚠️ *{site} stopped working* (last error), ✅ *{site} works again*,
  🆕 *update available for {site}* (with a reminder to run `make plugins-update`).

## 5. User flow

1. Main keyboard gains **🔎 Search**.
2. Category menu: Anime · Movies · TV · Music · Games · Software · Books ·
   Adult (only when enabled) · 🤷 Not sure · ✖ Cancel.
3. "What should I search for?" → user types the query.
4. Message becomes "🔎 Searching N sites…", then the results page: 10 numbered
   results per page (`name · size · 🌱 seeders · site`), number buttons 1–10,
   page row (`«  1 2 3 … n  »`), **🔎 Search again**, **✖ Cancel**.
5. Tap a number → **details card**: name, size, seeders/leechers, date, site, and a
   link to the torrent's page on the origin site (when the plugin provides one);
   **⬇️ Download** · **⬅️ Back to results** · **✖ Cancel**.
6. **Download:**
   - If the reported size alone already exceeds the server's capacity → card shows
     "❌ This is too large to download on this server." with **⬅️ Back to results**
     and **🏠 Main menu**.
   - Otherwise the bot posts "⬇️ {name}" (the anchor message the job replies to and
     cleans up), resolves the link (magnet / `.torrent` URL via the existing SSRF-safe
     fetcher / plugin resolve), and calls `jobs.submit(...)`.
   - If the pipeline's exact size check fails for a search job, the status shows the
     same too-large text and the same two buttons.
7. **✖ Cancel / 🏠 Main menu** end the session and delete its messages.
   No results → "Nothing found" + Search again. Every site failed or the service is
   down → "Search isn't available right now".

## 6. History

- Main keyboard gains **🕘 History** with two views, **Downloads** and **Searches**,
  paginated like search results. Each user only ever sees their own entries.
- **Downloads:** one entry per job from any source (pasted link, file, search):
  name, size, date, outcome (sent / failed / cancelled / too large), and **🔁 Download
  again**, which starts a normal job from the stored source (resends instantly within
  the 1-minute window, resumes kept files within 5 minutes, otherwise downloads).
  Stored source: magnet URI, `.torrent` URL, or the `.torrent` file bytes (≤ 5 MB,
  already validated).
- **Searches:** category + query + date, tap to run it again.
- **🗑 Clear history** (with a confirm step) per user.
- Retention: keep the newest 50 downloads and 20 searches per user (pruned on
  insert); a daily job deletes entries older than 30 days.
- Storage: tables `history_downloads(id, user_id, created_at, name, size, info_hash,
  source_kind, source_text, source_blob, outcome, job_id)` and
  `history_searches(id, user_id, created_at, category, query)`, all through bound
  parameters (existing SQL guard test extended). Removing or banning a user deletes
  their history.

## 7. Admin controls

New **🔌 Search sites** button: plugin list with status (✅ healthy · ⚠️ failing ·
⛔ turned off) and a toggle per plugin, the **Adult category** toggle, and
**Re-check now** (runs the health check).

## 8. Changes to existing behavior

- `err_too_large` (pasted links) no longer shows the server's capacity; same wording
  as the search version.
- `jobs.submit` gains an optional origin so a search-started job can show the
  Back to results / Main menu buttons when it's too large.
- Every job records a history entry and updates its outcome when it ends.
- `docker-compose.yml` gains the `search` service and the two networks; `Makefile`
  gains `plugins-update`; README documents search and plugin safety.

## 9. Configuration

Bot `.env`: `SEARCH_URL` (default `http://search:8080`), `SEARCH_SESSION_MIN` (10),
`HISTORY_DOWNLOADS` (50), `HISTORY_SEARCHES` (20), `HISTORY_DAYS` (30).
Search service (compose `environment`, not secrets): `SEARCH_PLUGIN_TIMEOUT_SEC`
(15), `SEARCH_MAX_RESULTS` (100), `SEARCH_HEALTHCHECK_HOURS` (24).

## 10. Error handling

Service down → "unavailable", rest of the bot unaffected. Plugin crash, timeout,
over-size or malformed output → that plugin skipped for the request (logged). Plugin
data is untrusted: validated, truncated, HTML-escaped before display; downloaded
`.torrent`s go through the existing size/type/content checks.

## 11. Testing

- Search service: checksum refusal; timeout kill (hanging fake plugin); resource
  limits; junk/oversized output rejected; merge/dedupe/sort; resolve; health check
  scoring; request with disabled plugins / adult off.
- Container config test: search service has no `env_file`, no `./data` volume, no
  ports, is on an internal network.
- Bot: every menu state (category, query, pages, card, too large both ways, back,
  main menu, cancel, expiry, unavailable, nothing found), both languages, handoff to
  `jobs.submit` with fakes, callback authorization.
- Alerts: status transitions produce exactly one message each, none after a restart
  with unchanged state; update-available detection with a changed upstream file.
- History: recorded for every job source, outcome updates, re-download from each
  source kind, per-user isolation (user A can't open or trigger user B's entries via
  crafted callback data), pruning by count and age, clear, deletion on ban/remove.
- Server smoke test: live searches on nyaa.si and one general site.

## 12. Out of scope

Private trackers and logins; Jackett/Prowlarr; automatic plugin updates; scraping
torrent pages for descriptions/file lists (the origin page link covers it); admin
access to other users' history.
