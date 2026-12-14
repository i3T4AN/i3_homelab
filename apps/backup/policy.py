"""Explicit source coverage. Secrets and observed volume identities live in private config."""
from common import EXCLUDES
HOSTS={'mac':('@@user.mac@@','@@address.mac@@'),'linux':('@@user.linux@@','@@address.linux@@'),
       'workstation':('@@user.workstation@@','@@address.workstation@@'),'pi':('@@user.pi@@','@@address.pi@@'),
       'proxmox':('root','@@address.proxmox@@')}
CTIDS={'media':@@container.media@@,'gateway':@@container.gateway@@,'backup':@@container.backup@@,'sentinal':@@container.sentinal@@,'lapi':@@container.lapi@@}
DEVICES={
 'mac':{'name':'Mac control node','agent':'mac','kind':'mac','address':'@@address.mac@@',
  'roots':['/System/Volumes/Data'],'coverage':'Account files, applications, Keychain, system configuration, sync and Git. macOS reinstall first.',
  'git_dirs':['/Users/@@user.mac@@/.local/state/homelab-git'],
  'warnings':['macOS-protected system indexes, device/service state and SystemKey are excluded; recreate/re-authorize them after macOS reinstall. User files and user Keychains remain included.'],'coverage_warnings':['macOS-protected system indexes, device/service state and SystemKey are excluded; recreate/re-authorize them after macOS reinstall. User files and user Keychains remain included.'],
  'excludes':['/System/Volumes/Data/.Spotlight-V100', '/System/Volumes/Data/private/var/db/ConfigurationProfiles/Store', '/System/Volumes/Data/private/var/db/CoreDuet/Knowledge', '/System/Volumes/Data/private/var/db/DifferentialPrivacy', '/System/Volumes/Data/private/var/db/DumpPanic', '/System/Volumes/Data/private/var/db/KernelExtensionManagement/Staging', '/System/Volumes/Data/private/var/db/MobileIdentityService', '/System/Volumes/Data/private/var/db/Spotlight', '/System/Volumes/Data/private/var/db/Spotlight-V100', '/System/Volumes/Data/private/var/db/SystemKey', '/System/Volumes/Data/private/var/db/appinstalld', '/System/Volumes/Data/private/var/db/fpsd/dvp', '/System/Volumes/Data/private/var/db/installcoordinationd', '/System/Volumes/Data/private/var/db/lockdown', '/System/Volumes/Data/private/var/db/oah', '/System/Volumes/Data/private/var/db/searchparty', '/System/Volumes/Data/private/var/db/sysdiagnose/com.apple.sysdiagnose', '/System/Volumes/Data/private/var/networkd/db', '/System/Volumes/Data/private/var/protected/trustd/private', '/System/Volumes/Data/private/var/vm/**','/System/Volumes/Data/private/var/folders/**',
   '/System/Volumes/Data/Library/Caches/**','/System/Volumes/Data/Users/*/Library/Caches/**',
   '/System/Volumes/Data/Library/Application Support/Homelab Backup/restores/**']},
 'linux':{'name':'Linux workstation','agent':'linux','kind':'linux','address':'@@address.linux@@',
  'roots':['/','/boot/efi'],'coverage':'Root filesystem, all home/configuration files, EFI and the separate SATA SSD.',
  'extra_volumes':[{'uuid':'@@volume.linux_data@@','filesystem':'ext4'},
                   {'uuid':'@@volume.linux_boot@@','filesystem':'vfat'}]},
 'workstation':{'name':'Workstation NUC','agent':'workstation','kind':'linux','address':'@@address.workstation@@',
  'roots':['/','/boot/efi'],'coverage':'OS files, desktop/Remmina, users, protected sync service data, settings and private Git.',
  'git_dirs':['/home/@@user.workstation@@/.local/state/homelab-git']},
 'pi':{'name':'Raspberry Pi','agent':'pi','kind':'linux','address':'@@address.pi@@',
  'roots':['/','/boot/firmware'],'coverage':'Root and boot files, Pi-hole Teleporter/database exports, DNS and network configuration.',
  'sqlite':['/etc/pihole/gravity.db','/etc/pihole/pihole-FTL.db']},
 'proxmox':{'name':'Proxmox host & data','agent':'proxmox','kind':'proxmox','address':'@@address.proxmox@@',
  'roots':['/','/boot/efi','/etc/pve','@@path.archives@@'],
  'coverage':'Hypervisor/configuration, private Git, guest definitions, complete i3 data on the archive drive.',
  'extra_volumes':[],
  'sqlite':['@@path.archives@@/state/saved-pages.sqlite','/var/lib/pve-cluster/config.db'],
  'git_dirs':['@@path.git@@']},
 'media':{'name':'Plex & web services','agent':'media','kind':'container','address':'CT@@container.media@@ · @@address.media@@',
  'roots':['/'],'coverage':'Plex settings/databases, magnet history, downloader, web apps, WARP and all service configuration. Videos excluded.',
  'sqlite':['/var/lib/magnet-drop/magnet-catalog.sqlite3','/var/lib/command-center/state.sqlite3','/var/lib/homelab-tv/tv.sqlite3','/var/lib/i3mation/state.sqlite3']},
 'gateway':{'name':'Tailscale gateway','agent':'gateway','kind':'container','address':'CT@@container.gateway@@ · @@address.gateway@@',
  'roots':['/'],'coverage':'Gateway root files, Tailscale identity/configuration, routes, firewall and boot services.'},
 'backup':{'name':'Backup control center','agent':'backup','kind':'container','address':'CT@@container.backup@@ · @@address.backup@@',
  'roots':['/'],'coverage':'This app, job history, recovery logic, keys and service configuration. Repository data excluded.',
  'sqlite':['/var/lib/homelab-backup/server.sqlite']},
 'sentinal':{'name':'Sentinal','agent':'sentinal','kind':'container','address':'CT@@container.sentinal@@ · @@address.sentinal@@',
  'roots':['/'],'coverage':'Security history, service configuration, TLS identity, reporter and dashboard.',
  'sqlite':['/var/lib/sentinal/history.db']},
 'lapi':{'name':'LAPI','agent':'lapi','kind':'container','address':'CT@@container.lapi@@ · @@address.lapi@@',
  'roots':['/'],'coverage':'API, registry, client hashes, audit history, TLS identity and restricted SSH key.',
  'sqlite':['/var/lib/lapi/state.db']},
 'network':{'name':'Network & JetKVM records','agent':'proxmox','kind':'network','address':'Router · switch · JetKVM',
  'roots':['/var/lib/homelab-backup/network-records'],
  'coverage':'Available appliance recovery records, addressing, reservations and rebuild instructions.',
  'warnings':['Manual coverage: current native router/switch/JetKVM configuration exports are not available. Saved records cannot guarantee a complete live appliance configuration.'],
  'coverage_warnings':['Network appliances have documented/manual recovery coverage; current native exports remain required.']},
}
for ident,dev in DEVICES.items():
 dev.setdefault('warnings',[])
 if ident!='mac':dev['excludes']=list(EXCLUDES)
 for db in dev.get('sqlite',[]):dev['excludes'].extend([db,db+'-wal',db+'-shm'])
 for gitdir in dev.get('git_dirs',[]):
  dev['excludes'].append(gitdir+'/**')
  if ident=='mac':dev['excludes'].append('/System/Volumes/Data'+gitdir+'/**')
 if ident=='media':dev['excludes'].append('/var/lib/plexmediaserver/Library/Application Support/Plex Media Server/Plug-in Support/Databases/**')
 if ident=='proxmox':dev['excludes'].append('@@path.git@@/**')
