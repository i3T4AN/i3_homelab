"""Drive purpose labels and lab-only filesystem allocation; no disk scans/mounts."""
ROLES={
 '@@drive.media@@':{'label':'Plex media','category':'plex'},
 '@@drive.archives@@':{'label':'i3 offline library','category':'i3'},
 '@@drive.backup@@':{'label':'Lab backups','category':'backups'},
 '@@drive.offsite@@':{'label':'Off-site backup copy','category':'offsite','offsite':True},
 '@@drive.spare@@':{'label':'Spare internal storage','category':'spare'},
 '@@drive.system@@':{'label':'Proxmox system & containers','category':'system'},
}
CATEGORIES={'plex':'Plex media','i3':'i3 offline library','backups':'Lab backups','system':'Systems & other files','spare':'Spare storage'}

def label_drive(drive,overrides=None):
    role={**ROLES.get(drive.get('serial') or drive.get('id'),{}),**(overrides or {}).get(drive.get('serial') or drive.get('id'),{})}
    return {**drive,'label':role.get('label',drive.get('name','Drive')),'category':role.get('category','system'),'offsite':bool(role.get('offsite'))}

def summarize(drives):
    present=[d for d in drives if d.get('present',True) and d.get('device_online')]
    lab=[d for d in present if not d.get('offsite')]
    volumes={}
    for d in lab:
        for v in d.get('volumes',[]):
            key=(d['device_id'],v.get('uuid') or v['mount'])
            if key not in volumes:volumes[key]=(v,d.get('category','system'))
    buckets={key:{'id':key,'label':label,'used':0,'total':0} for key,label in CATEGORIES.items()}
    total=free=0
    for volume,category in volumes.values():
        size=max(0,volume.get('total',0));available=max(0,min(size,volume.get('free',0)))
        bucket=buckets.get(category,buckets['system']);bucket['used']+=size-available;bucket['total']+=size
        total+=size;free+=available
    return {'total':total,'used':total-free,'free':free,'physical_total':sum(d.get('size',0) for d in lab),
            'connected_drives':len(lab),'missing_drives':sum(not d.get('present',True) for d in drives if not d.get('offsite')),
            'offsite_connected':sum(bool(d.get('offsite')) for d in present),'allocation':list(buckets.values())}
