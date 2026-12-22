# transmit-to-telegram

A Telegram bot that downloads torrents on your server and sends the files to you in Telegram.

1. Send the bot a **magnet link**, a **link to a .torrent file**, or a **.torrent file**.
2. The bot checks the torrent: its size, whether it fits on the server, and whether it contains unsafe file types. It then tells you how big it is and roughly how long the download and the upload to Telegram will take.
3. You press **Download** (or **Cancel**).
4. The bot downloads the torrent and sends it to you:
   - a single file up to 2 GB → sent as-is
   - several files up to 2 GB → sent as one `name.zip`
   - anything bigger → one zip, cut into `name_part01.zip`, `name_part02.zip`, … (see [Joining split downloads](#joining-split-downloads))
5. **One minute later everything is deleted**: the files and messages in the chat, and the files on the server. Save or forward what you need before then. If someone sends the same torrent again within that minute, the bot re-sends it instantly and the minute starts over.

If you cancel a download partway through, what was already downloaded stays on the server for **5 minutes**. Send the same torrent again within that time and the download continues from there instead of starting over. Otherwise it's deleted.

Only people the admin authorizes can use the bot. Everyone else is ignored completely.

## Requirements

- A Linux server (or any machine) with Docker and Docker Compose v2
- A bot token from [@BotFather](https://t.me/BotFather)
- An `API_ID` and `API_HASH` from [my.telegram.org](https://my.telegram.org) → *API development tools*.
  Telegram only lets bots upload files over 50 MB through this API, so these are required for anything up to 2 GB.
- Your numeric Telegram user ID (e.g. from [@userinfobot](https://t.me/userinfobot)). This account becomes the admin.

## Setup

```sh
make env        # creates .env from .env.example with your user/group IDs
nano .env       # fill in BOT_TOKEN, ADMIN_ID, API_ID, API_HASH
make up         # builds the image and starts the bot
make logs       # check it logged in
```

The bot never runs as root. If you run `make env` as root (e.g. on a fresh server), the container user is set to `10001` instead, and `make up` hands `./data` to that user. `make up` refuses to start if `PUID` or `PGID` in `.env` is `0`.

Then open your bot in Telegram, send `/start`, and choose a language.

## Commands

| Command | What it does |
|---|---|
| `make env` | Create `.env` from the template (never overwrites an existing one) |
| `make up` | Build and start the bot in the background |
| `make down` | Stop the bot (data is kept) |
| `make restart` | Restart the bot |
| `make logs` | Follow the logs |
| `make ps` | Show container status |
| `make plugins-fetch` | Download the search plugins that aren't bundled (`make up` does this for you) |
| `make plugins-update` | Check the search plugins for new versions; you review and accept each one (needs Python 3.12+) |
| `make test` | Run the linter and tests inside a container, with no network |
| `make lint` | Run the linter only |
| `make clean` | Remove the container and images (keeps `./data`) |
| `make purge` | Delete `./data`: users, settings, session, downloads (asks first) |

## Using the bot

**Everyone:** the keyboard has **📥 Send torrent** and **🌐 Language** (English / فارسی). You can also just paste a link or drop a `.torrent` file at any time. `/cancel` stops your current download.

Each user can run one download at a time. Downloads from different users run in parallel as long as they fit in the storage. If there isn't room right now, you're put in the queue and shown an estimated start time. That message stays until your file is sent.

**🕘 History** lists your own past downloads (newest first) with how each ended — sent, failed, cancelled or too large. Tap one and **🔁 Download again** to retry it; it goes through the normal check and confirmation. Only you can see your history. The bot keeps your last 50 downloads for up to 30 days (`HISTORY_DOWNLOADS`, `HISTORY_DAYS`), and **🗑 Clear history** deletes it. Banning or removing a user deletes theirs.

**🔎 Search** finds torrents without leaving Telegram: pick a category (or 🤷 Not sure to search every site), send a name, and browse the results 10 per page. Tap a number for details — size, seeders, date, site, and a link to the page on the site — then **⬇️ Download** to get it through the usual check, confirm and send steps. If something is too large for the server, the bot says so and offers to go back to the results. ✖ Cancel or 🏠 Main menu closes the search; an untouched search closes itself after 10 minutes. Your searches are listed in 🕘 History → 🔎 Searches, where one tap searches again.

The admin's **🔌 Search sites** shows which sites work (✅), are failing (⚠️) or are turned off (⛔), lets you turn any site off or on, switch the 🔞 Adult category (on by default), and re-check all sites now. The bot also messages the admin when a site stops working, starts working again, or has an update waiting for `make plugins-update`.

**Admin** (the `ADMIN_ID` account) also gets:

- **👥 Users**: everyone who has been added, shown by ID and @username. Tap someone to **Authorize**, **Ban**, **Unban** or **Remove** them. **Add by ID** and **Ban by ID** accept a numeric ID, a message forwarded from that person, or a shared contact.
- **👤 Pick a contact**: opens Telegram's contact picker. The bot reads the chosen user's ID and shows their card.
- **💾 Storage**: shows disk usage and lets you set a storage limit in GB. The bot never uses more than this limit or the real free disk space minus a safety margin, whichever is smaller.
- `/allow ID`, `/ban ID`, `/unban ID`. You can also reply to a forwarded message with `/allow` or `/ban`.

Banning or removing someone also cancels any download they have running.

## Joining split downloads

Downloads over the part size (1950 MB by default) arrive as `name_part01.zip`, `name_part02.zip`, …. The bot also sends these instructions:

1. Save **all** the parts into the same folder.
2. Join them into one zip, from a terminal in that folder:
   - **Windows** (Command Prompt): `copy /b "name_part*.zip" "name.zip"`
   - **Mac** (Terminal): `cat "name"_part*.zip > "name.zip"`
   - **Linux**: `cat "name"_part*.zip > "name.zip"`
3. Open `name.zip` like any other zip. You can delete the parts afterwards.

The part numbers are zero-padded (`01`, `02`, … `10`), so the parts sort in the right order for these commands.

## Configuration

All settings are in `.env`. `.env.example` documents each one. The ones you're most likely to change:

| Variable | Default | Meaning |
|---|---|---|
| `PART_SIZE_MB` | 1950 | Size of each zip part (Telegram's limit is 2000 MB) |
| `MAX_ACTIVE_DOWNLOADS` | 3 | Downloads (one per user) that may run at the same time |
| `CLEANUP_DELAY_SEC` | 60 | How long files and messages stay before being deleted |
| `CANCELLED_KEEP_SEC` | 300 | How long a cancelled download's files stay, so it can be continued |
| `HISTORY_DOWNLOADS` / `HISTORY_DAYS` | 50 / 30 | Download history kept per user, and for how long |
| `STALL_TIMEOUT_MIN` | 15 | A download with no progress this long counts as broken |
| `BLOCKED_EXTENSIONS` | exe, msi, bat, … | Torrents containing these file types are rejected |
| `PUBLISH_PORT` | 0 | `1` opens `TORRENT_PORT` on the host for faster downloads |
| `MEM_LIMIT` / `CPU_LIMIT` | 1g / 1.0 | Container resource limits |

## How it behaves when things go wrong

- **Broken or stalled download:** retried up to 3 times, resuming from what was already downloaded. If it still fails, the user is told and the next queued download starts.
- **Failed upload to Telegram:** each file or part is retried up to 3 times.
- **Magnet link with no peers:** gives up after `METADATA_TIMEOUT_SEC` and tells the user.
- **No reply to the confirmation:** cancelled after `CONFIRM_TIMEOUT_SEC`.
- **Admin lowers the storage limit:** queued downloads that no longer fit are removed from the queue, and their users are told.
- **Bot restarts mid-download:** the download stops, and the user is told. Files that changed in the last 5 minutes are kept, so sending the same torrent again continues from them. Older leftovers are deleted, and pending chat and file deletions still happen.
- **Leftover files:** once a minute the bot deletes anything in its download folder that no job owns and that hasn't changed in 5 minutes. Files of running jobs, including uploads in progress, are never touched.
- **Uploads:** up to 8 parts of a file are sent to Telegram at once, which is roughly twice as fast as one at a time. Each part is retried on errors, and Telegram's rate limits are respected. The progress message shows the speed and the time left.

## Security

- The container runs as your user, or `10001` when set up as root. Never as root. Its filesystem is read-only, it has all Linux capabilities dropped, and `no-new-privileges` is set. It also has process, memory and CPU limits.
- It can only write to `./data`, which holds the SQLite database, the Telegram session and downloads in progress. Nothing else on the host is mounted. There's no Docker socket, no privileged mode and no host networking.
- By default no ports are opened. UPnP, NAT-PMP and local peer discovery are off, so the bot doesn't touch your router or LAN. Nothing is seeded after a download finishes.
- Links to `.torrent` files are only fetched from public addresses. Private, loopback and link-local addresses (including cloud metadata endpoints) are refused, including after redirects. Files are capped at 5 MB and must be real torrents.
- Torrents are rejected if they contain blocked file types, symlinks, or paths that try to escape the download folder.
- User-supplied text (torrent names, links, Telegram names) only ever reaches SQLite as bound parameters, never as part of the SQL. Tests check this with hostile inputs, and a guard test fails if a query is ever built from a value.
- `.env` holds your bot token and API hash. `make env` makes it readable by you only. Don't commit it (it's in `.gitignore`).

## Search plugins

Search uses community qBittorrent search plugins, which are third-party Python code. They run in a separate `search` container that has none of the bot's secrets or data: no `.env`, no `./data`, no ports, a read-only filesystem, no capabilities, and a 640 MB memory cap. Each plugin call runs as its own short-lived process with a 15-second limit and its own memory, CPU and output limits, in a fresh temporary folder, with an empty environment.

Most plugins are bundled in this repository. 19 have no license, so they can't be: `make up` downloads those from their authors instead. If one can't be downloaded, search runs without that site and the next `make up` tries again.

Only pinned copies in `search/plugins/` ever run. Each file's SHA-256 is recorded in `manifest.json`, and a file that doesn't match is refused. `make plugins-update` fetches each plugin's current version, runs a static safety scan, shows you the diff, and updates only what you accept. Nothing updates on its own. The service also runs a test search per plugin at startup and daily, and skips plugins that fail until they recover.

To keep searches quick, a site is stopped once it has returned 100 results, or 5 seconds after its first results (`SEARCH_RESULT_GRACE_SEC`); whatever it found by then is kept. Sites that return nothing get the full 15 seconds. Up to 10 sites are searched at once (`SEARCH_CONCURRENCY`).

## Development

The code is in `src/ttt/`:

| Module | Role |
|---|---|
| `bot.py` | Telegram handlers, menus, admin panel |
| `jobs.py` | Job lifecycle: check → confirm → queue → download → upload → cleanup |
| `scheduling.py` | Queue decisions and start-time estimates (pure functions) |
| `storage.py` | Space needed per job, limits, reservations |
| `packager.py` | Raw file / zip / streamed `name_partNN.zip` parts |
| `uploader.py` | Parallel part uploads to Telegram |
| `cleanup.py` | Saved schedule of chat messages and files to delete |
| `torrent/` | Input validation, safe `.torrent` URL fetching, libtorrent engine |
| `db.py` | SQLite (users, settings, jobs, pending deletions) |
| `i18n/` | English and Persian strings |

`make test` runs the linter and the test suite in a container.

### Contributing

`main` only changes through pull requests, and the `bot` and `search` checks must pass. Run `make test` first, and use [Conventional Commits](https://www.conventionalcommits.org/) for the PR title (e.g. `fix(upload): retry on timeout`): PRs are squash-merged and the title becomes the commit message.

### Versions

Releases follow [Semantic Versioning](https://semver.org/) and are tagged `vX.Y.Z`. A major version means you need to do something when upgrading, such as changing `.env`. The [releases page](https://github.com/darhelm/transmit-to-telegram/releases) lists what changed.

## Responsible use

You're responsible for what you download. Only download content you have the right to download and share.

## License

[GPL-3.0-or-later](LICENSE). The bundled search plugins were written by other people and keep their own licenses: see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
