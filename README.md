# i3 Homelab Config

**Eight self-hosted apps for a private Proxmox lab.** Check the fleet, schedule a morning health report, browse offline references or turn a Plex library into live channels. The apps share an inventory and a launcher. Each has its own Python service and browser interface.

[Run the preview](#run-the-preview) · [Explore the apps](#explore-the-apps) · [Configure a lab](#configure-a-lab) · [Deployment guide](docs/deployment.md) · [License](#license)

![Command Center showing six sample systems, storage allocation and the health indicator](docs/images/command-center.png)

This is a source distribution for people who manage their own infrastructure. The preview runs on one computer. A live installation needs a private network, a TLS reverse proxy, host provisioning and service credentials. Every screenshot here uses fictional data.

## Run the preview

Use Python 3.11+ on Linux or macOS with the system time zone database. Run these commands from the repository root. The preview uses the standard library.

```sh
python3 -B configure.py --demo
python3 -B demo.py command-center
```

Open [the loopback preview](http://127.0.0.1:8900/). Stop it with Ctrl+C. To explore another app, reuse the rendered files and change the app name.

```sh
python3 -B demo.py i3mation
```

Try **Morning lab check** under **Build from a recipe**. Inspect the daily trigger, the LAPI query and the result passed to the next block. The preview serves the real interface with simulated responses. Edits are temporary. Jobs, terminals, downloads, streaming and notifications are disabled. Use any six digits at the LAPI demo prompt. Never enter a real credential.

The renderer creates a fresh directory on each first run and refuses to overwrite it. Move an old preview aside before rendering again. Run `python3 -B -m unittest -v test_release` for the offline checks. Install Node.js to include JavaScript syntax checks.

## Explore the apps

| Preview name | What it does | Main integration |
| --- | --- | --- |
| [command-center](apps/command-center/) | Shows devices, containers, drives, activity and terminals | SSH collectors, Proxmox |
| [backup](apps/backup/) | Tracks source coverage, backup generations, off-site copies and recovery | Restic, SFTP |
| [sentinal](apps/sentinal/) | Collects agent reports, login activity, service checks and DNS summaries | Host agents, Pi-hole |
| [magnet-drop](apps/magnet-drop/) | Routes links to a library, tracks transfers and browses completed files | qBittorrent, Plex |
| [lapi](apps/lapi/) | Exposes the inventory, health queries, registered actions and automation controls | HTTPS, CLI, stdio MCP |
| [i3mation](apps/i3mation/) | Builds workflows from triggers, conditions, approvals and actions | LAPI, Telegram |
| [tv](apps/tv/) | Builds a daily guide and joins each channel at its current program | Plex, FFmpeg, HLS |
| [i3nternet](apps/i3nternet/) | Searches local archives, reads pages and saves snapshots | Kiwix, aria2, SQLite |

### Build a workflow

![i3mation builder showing the daily trigger and a lab health query](docs/images/i3mation.png)

Start with a schedule or Telegram trigger. Give the first query a name, then use that result in a comparison or a message. Group saved automations into folders and use the Jobs view to inspect runs. Approval blocks hold work for an explicit decision from the paired Telegram account. Leave approval-dependent workflows disabled until delivery and replies have been tested.

Browse the [morning check](apps/i3mation/morning-check.json), [monitor recipes](apps/i3mation/monitor-flows.json) and [Telegram reports](apps/i3mation/telegram-reports.json). Rendering them does not import or schedule them.

### Operate and recover

| Backup | Sentinal |
| --- | --- |
| [![Backup coverage and latest published generation](docs/images/backup.png)](docs/images/backup.png) | [![Sentinal reporting status and sign-in counts](docs/images/sentinal.png)](docs/images/sentinal.png) |
| Check the last complete generation before taking an off-site copy. Test a staged restore on separate storage. | Check the age of each agent report before investigating a change or failed sign-in. |

### Query and research

| LAPI | i3nternet |
| --- | --- |
| [![LAPI device registry with synthetic sample ages](docs/images/lapi.png)](docs/images/lapi.png) | [![i3nternet offline search page](docs/images/i3nternet.png)](docs/images/i3nternet.png) |
| Start with a read-only client and run `lapi lab health`. The [MCP configuration](apps/lapi/mcp.json) starts the same client over stdio. | Search downloaded ZIM files locally. Opening a live URL or updating archives requires network access. |

### Organize and watch

| Magnet Drop | i3 TV |
| --- | --- |
| [![Magnet Drop with sample library destinations](docs/images/magnet-drop.png)](docs/images/magnet-drop.png) | [![i3 TV with fictional programs and a live guide](docs/images/tv.png)](docs/images/tv.png) |
| Match each destination to a qBittorrent category and Plex library. Use content you have permission to download. | Schedules persist between visits. FFmpeg starts on demand when someone tunes in. |

## Configure a lab

[lab.toml](lab.toml) is the blank settings template. [example.json](example.json) illustrates the field types with documentation addresses and dummy values. The source under `apps/` contains substitution markers. Run services from rendered output.

```sh
umask 077
cp -n lab.toml site.toml
# Fill site.toml locally using the field guide below.
python3 -B configure.py
```

| Section | Values |
| --- | --- |
| `address`, `container`, `port` | IPv4 addresses by role, five unique integer guest IDs, distinct integer service ports from 1024 through 65535. The HTTPS entry point uses 443. |
| `user` | Local SSH usernames for the four non-hypervisor computers. |
| `site` | IANA time zone, trusted IPv4 CIDR containing the media host, latitude and longitude separated by a comma, bot name without @, first restore-check date in YYYY-MM-DD format. |
| `path` | Absolute host and guest paths. Match each pair to the same storage through your container mounts. See the [mount map](docs/deployment.md#storage). |
| `volume`, `drive` | Filesystem UUIDs and physical disk serials. The Linux boot partition uses the short FAT identifier. |
| `sensor` | Twelve hexadecimal characters from collector sensor IDs. The default rule set assumes a common CPU sensor ID. |
| `library`, `directory` | Five distinct display names and corresponding single directory names. Use the same names in Plex and qBittorrent. |
| `credentials` | Six-digit PIN as a string, qBittorrent login, Plex token and Telegram private chat ID and token. Set both Telegram values to the string `disabled` to skip pairing. |

**Keep the entire build private.** `build/apps/` contains the configured sources, including addresses and storage identifiers. `build/hosts/` contains per-machine files, including fresh session secrets, agent tokens and Restic passwords. Keep an encrypted recovery copy. Running a new build creates new credentials. Preserve existing repository passwords and deployed keys when upgrading.

The [deployment guide](docs/deployment.md) covers service placement, TLS, storage, agents and verification. The template assumes a fixed set of machine roles. Review the backup policy and monitoring rules before adapting it to a different inventory.

## License

Original code and documentation are distributed under the [MIT License](LICENSE). Bundled terminal assets retain the [xterm.js notices](apps/command-center/XTERM-LICENSE). The video player retains the [HLS.js notices](apps/tv/HLS-LICENSE) and [Apache License 2.0](apps/tv/LICENSE-APACHE). No media, downloaded archives, private keys or recovery images are included.
