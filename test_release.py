"""Offline release tests. Never invoke a live agent, relay or database."""
import copy
import hashlib
import hmac
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import tomllib
import unittest

import configure
import native


class Release(unittest.TestCase):
    def test_template(self):
        blank = tomllib.loads((configure.ROOT/'lab.toml').read_text())
        self.assertEqual(blank.keys(),configure.EXAMPLE.keys())
        for group, values in configure.EXAMPLE.items():
            self.assertEqual(blank[group], dict.fromkeys(values, ''))
        with self.assertRaises(ValueError):
            configure.validate(blank)

    def test_invalid(self):
        for group, key, value in [
            ('site','timezone','../UTC'), ('site','coordinates','125,0'),
            ('address','media','bad'), ('path','media','/mnt/../tmp'),
            ('directory','films','../etc'), ('library','series','<img>'),
            ('user','mac',"x';"), ('container','media',True), ('port','lapi',0),
            ('container','media',302), ('credentials','telegram_chat','-77')
        ]:
            config = copy.deepcopy(configure.EXAMPLE)
            config[group][key] = value
            with self.subTest(group=group, key=key), self.assertRaises(ValueError):
                configure.validate(config)

    def test_site(self):
        cfg = copy.deepcopy(configure.EXAMPLE)
        cfg['container']['media'] = 777
        cfg['port']['backup_agent'] = 9443
        cfg['site']['timezone'] = 'Europe/Lisbon'
        cfg['credentials'].update(qbit_password='private-test-value',plex_token='private-test-plex')
        with tempfile.TemporaryDirectory() as work:
            dest = Path(work)/'out'
            configure.render(cfg,dest)
            native.generate(cfg,dest)
            with self.assertRaises(FileExistsError):
                configure.render(cfg,dest)
            apps = dest/'apps'
            for path in apps.rglob('*'):
                if not path.is_file() or path.suffix=='.png':
                    continue
                text = path.read_text()
                self.assertNotIn('private-test-',text)
                self.assertIsNone(configure.TOKEN.search(text))
                if path.suffix == '.js' and shutil.which('node'):
                    subprocess.run(['node','--check',str(path)],check=True)
                if path.suffix == '.sh':
                    subprocess.run(['bash','-n',str(path)],check=True)
            hosts = dest/'hosts'
            for path in hosts.rglob('*'):
                if path.is_file():
                    self.assertEqual(path.stat().st_mode & 0o077,0)
                    if path.suffix == '.json':
                        json.loads(path.read_text())
            def read(name):
                return json.loads((hosts/name).read_text())
            center = read('media/etc/command-center.json')
            self.assertIn(777,center['terminal_containers'])
            self.assertIn('777',(apps/'lapi/bridge.py').read_text())
            self.assertIn('Europe/Lisbon',(apps/'tv/schedule.py').read_text())
            self.assertEqual(read('media/etc/magnet-drop.json')['qbit_password'],'private-test-value')
            key = hmac.digest(center['session_secret'].encode(),b'launcher-v1/backup','sha256')
            self.assertEqual(key,(hosts/'backup/etc/command-launch-backup.key').read_bytes())
            relay = (hosts/'lapi/etc/lapi/relay').read_bytes()
            self.assertEqual(hashlib.sha256(relay).hexdigest(),
                             (hosts/'media/etc/command-center-lapi.sha256').read_text())
            backup = read('backup/etc/homelab-backup/server.json')
            self.assertEqual(len(backup['agents']),10)
            for agent,token in backup['agents'].items():
                name = ('Library/Application Support/Homelab Backup/agent.json'
                        if agent == 'mac' else 'etc/homelab-backup-agent.json')
                data = read(agent+'/'+name)
                self.assertEqual(data['token'],token)
                self.assertTrue(data['server'].endswith(':9443'))
                for device, spec in data['devices'].items():
                    self.assertEqual(spec['password'],backup['devices'][device]['password'])


if __name__ == '__main__':
    unittest.main()
