# Deployment guide

[Overview and preview](../README.md) · [Settings template](../lab.toml) · [Sample inventory](../example.json)

The renderer prepares files locally. Provisioning, user creation, reverse proxy rules, key exchange, certificates, mounts, firewall policy and activation remain operator tasks. Use a disposable network and empty storage for the first installation. Never deploy the preview process.

## Placement

Use the rendered directories under `build/apps/`. Paths under `build/hosts/<role>/` mirror the destination filesystem on each machine. Install individual files with the correct service owner. Keep secret files mode 0600. Never serve a host directory or the whole build as a web root.

| Role | Runtime path | Frontend route | Port field |
| --- | --- | --- | --- |
| media | /opt/command-center | /command/ | command |
| media | /opt/magnet-drop | /magnet/ | magnet |
| media | /opt/i3mation | /i3mation/ | automation |
| media | /opt/homelab-tv | /tv/ | tv |
| media | /opt/i3nternet | /i3nternet/ | search |
| backup | /opt/homelab-backup | /backup/ | backup_ui |
| sentinal | /opt/sentinal | /sentinal/ | sentinal |
| lapi | /opt/lapi | /lapi/ | lapi |
| gateway | Tailscale routing | No public UI | Managed separately |

Inspect each systemd unit for users, state directories, mount requirements and write permissions. Install the TV directory as `homelab-tv` and the backup unit as `homelab-backup.service` to match the service registry. The media host runs five apps. Proxmox hosts five guests. The agent inventory also expects a Mac, two Linux computers, a Pi and the hypervisor. A network recovery record is an additional source handled by the hypervisor.

Core services use Python 3.11+ and the standard library on Linux. Install OpenSSH, systemd and the native tools for selected integrations. Media features require Plex, qBittorrent, FFmpeg and readable library files. Offline archives require Kiwix tools, kiwix-serve, aria2 and adequate storage. Backup requires Restic and restricted SFTP accounts. The supplied checks assume Pi-hole, Tailscale and a dedicated downloader namespace. Adapt those checks if your network differs.

## Storage

| Host path field | Guest path field | Purpose |
| --- | --- | --- |
| media | library | Media files visible to Plex, Magnet Drop and TV |
| archives | index | Offline archives, library index and saved pages |
| backup | store | Primary backup repository volume |
| external | — | Off-site backup target |
| sources | — | Temporary source mounts |
| git | — | Local bare repository covered by the host policy |

Identify drives by serial and filesystems by UUID. Verify actual mount points and backing devices before creating any marker. The backup store expects `.backup-volume` containing the backup UUID. The archive root expects `.i3nternet-volume` containing the archive UUID. Both validators compare the volume with the root filesystem. A marker alone cannot establish a correct mount.

Review [backup coverage](../apps/backup/policy.py), [exclusions](../apps/backup/common.py) and [sensor rules](../apps/i3mation/thermal_alerts.py) before generating a production build. These rules assume specific operating systems, filesystems and service names. Media files are excluded from the backup policy. Supply separate protection for any files you cannot replace.

## Private access

1. Put an authenticated TLS reverse proxy on the media address. Use a certificate valid for that address. Restrict access to trusted clients on your private network. Preserve the Host and HTTPS Origin, and strip the route prefix before forwarding to each app. Kiwix uses its own `/i3nternet/read/` prefix.
2. Restrict guest listeners to their intended peers. Backup UI and agent ingestion use separate ports. Sentinal and LAPI use TLS. Install backend certificates and keys at the paths used by their service entry points. Verify upstream certificates. Keep the LAPI frontend trust certificate at `/opt/lapi/server.crt` separate from its backend keypair in `/etc/lapi/`.
3. Strip client-supplied `X-Command-Session` headers. For embedded apps under `/command/<app>/`, use an internal proxy authorization subrequest to Command Center at `/api/launcher/<app>`. Forward only the verified response header. The [launcher module](../apps/command-center/launcher_auth.py) lists accepted names. Keep the short-lived launcher keys with their matching services.
4. LAPI calls the media proxy at `/_i3mation` and `/_lapi_cc/`. Restrict these locations to LAPI. Map them to the i3mation internal handler and the Command Center API respectively. Never expose internal relays to general clients. Restrict agent ingestion separately.
5. Provision separate SSH identities for collection, interactive terminals and the LAPI bridge. Pin host keys. Review the [collector](../apps/command-center/agent.py), [terminal transport](../apps/command-center/terminal_bridge.py) and [bridge](../apps/lapi/bridge.py) before granting any access. The Proxmox bridge expects its registry and lab block module in `/opt/lapi-bridge/`. Use a restricted forced command. Leave shell credentials uninstalled for clients that only need queries.

## Bring-up and verification

- **Start with read access.** Check the service logs, confirm an unauthenticated request cannot return private status and verify the six-digit login over HTTPS. Compare the inventory and sample ages with your actual hosts. Verify the proxy blocks forged launcher headers and direct internal requests.
- **Connect LAPI.** Issue a dedicated read token using the server's `issue read` command with a client name. Deliver it privately. Install the verified frontend certificate and token as `~/.config/lapi/server.crt` and `~/.config/lapi/token`. Install the rendered client as `lapi`. Test `lapi lab health` before connecting the stdio MCP client. Keep automation and shell roles separate.
- **Connect agents.** Install Sentinal and backup agents on each source with the matching per-host config, trust certificate and writable state directory. Sentinal reads its config beside the agent. On macOS set `HOMELAB_BACKUP_AGENT_CONFIG` to the generated agent file under Application Support and provide a native service definition. Configure each backup SFTP alias with a dedicated key, pinned host and isolated repository. Verify that one source cannot read another source's repository.
- **Prove recovery.** Keep dispatch paused until source and destination identities, exclusions and access have been checked. The coordinator supports explicit activation with `--activate`. Test a small disposable backup and restore into an empty staging location. Compare content before scheduling recurring jobs. Store the recovery kit and passwords separately from the backup drive.
- **Connect i3mation last.** Supply the dedicated LAPI runner token in `/etc/i3mation/token` and verified trust files `server.crt`, `backup.crt` and `sentinal.crt` in the same directory. Test a read-only workflow manually. For Telegram, start a private conversation with the bot and verify the intended numeric account. Test notification, denial and approval with harmless steps before enabling schedules.
- **Check optional services.** Confirm library categories, file permissions and Plex discovery before trying playback. Review the archive manifest and available space before starting the downloader. Opening live pages and downloading archives can generate external traffic.

## Updates and recovery

Keep a private encrypted copy of the deployed host configuration, certificates, identities, databases and repository passwords. A fresh render generates fresh secrets, even with the same TOML. For an update, compare rendered sources and migrate settings deliberately. Preserve the old host secrets, check service health and keep the previous release available for rollback.

The [recovery tools](../apps/backup/recovery/) expect actual recovery metadata and repositories. Start with their help output and staged recovery mode. Review targets before allowing any restore to write to a disk. A successful preview or an agent heartbeat says nothing about whether your data can be restored.
