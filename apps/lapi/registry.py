"""Public inventory and the operations shared by both sides of the SSH boundary."""
NODES = {
    'router': ('@@address.router@@', 'Router', ''),
    'switch': ('@@address.switch@@', 'Switch', ''),
    'jetkvm': ('@@address.jetkvm@@', 'Jetkvm', 'kvm'),
    'mac': ('@@address.mac@@', 'Mac', ''),
    'linux': ('@@address.linux@@', 'Linux', ''),
    'workstation': ('@@address.workstation@@', 'Workstation', ''),
    'proxmox': ('@@address.proxmox@@', 'Proxmox', 'pve'),
    'pi': ('@@address.pi@@', 'Pi', 'rpi pihole pi-hole'),
    'media': ('@@address.media@@', 'Media', 'ct@@container.media@@'),
    'gateway': ('@@address.gateway@@', 'Gateway', 'ct@@container.gateway@@'),
    'backup': ('@@address.backup@@', 'Backup', 'ct@@container.backup@@'),
    'sentinal': ('@@address.sentinal@@', 'Sentinal', 'ct@@container.sentinal@@'),
    'lapi': ('@@address.lapi@@', 'Lapi', 'ct@@container.lapi@@'),
}
TAIL = dict(pi='@@address.pi_tail@@', gateway='@@address.gateway_tail@@', jetkvm='@@address.jetkvm_tail@@')
GUESTS = dict(media=@@container.media@@, gateway=@@container.gateway@@, backup=@@container.backup@@, sentinal=@@container.sentinal@@, lapi=@@container.lapi@@)
UNITS = {
    'plex': ('media', 'plexmediaserver'),
    'magnet': ('media', 'magnet-drop'),
    'command': ('media', 'command-center'),
    'i3mation': ('media', 'i3mation'),
    'tv': ('media', 'homelab-tv'),
    'i3': ('media', 'i3nternet'),
    'qbit': ('media', 'qbittorrent'),
    'nginx': ('media', 'nginx'),
    'gateway': ('gateway', 'tailscaled'),
    'backup': ('backup', 'homelab-backup'),
    'sentinal': ('sentinal', 'sentinal'),
    'lapi': ('lapi', 'lapi'),
}
RESTART = ('magnet', 'tv', 'i3', 'sentinal', 'i3mation')
ALIASES = {a:k for k,(_,_,names) in NODES.items() for a in names.split()}
ALIASES.update({u:k for k,(_,u) in UNITS.items()})
ALIASES.update({'git':'repo','i3tv':'tv','magnet-drop':'magnet','cc':'command'})

# Fixed application entry points. Verification never accepts a path from the client.
APPS = {'i3mation':'i3mation', 'tv':'tv', 'command':'command-center', 'magnet':'magnet-drop', 'i3':'i3nternet',
        'backup':'backup', 'sentinal':'sentinal', 'lapi':'lapi'}
