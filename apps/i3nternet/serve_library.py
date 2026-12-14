#!/usr/bin/python3
import os
from pathlib import Path
import time
import xml.etree.ElementTree as ET
from common import config, volume_ready

cfg = config(); library = Path(cfg['root']) / 'state/library.xml'
while True:
    try:
        if volume_ready(cfg) and ET.parse(library).getroot().find('book') is not None:
            break
    except (OSError, ET.ParseError): pass
    time.sleep(2)
os.execvp('kiwix-serve', ['kiwix-serve', '--library', '--monitorLibrary',
    '--address=127.0.0.1', '--port=@@port.kiwix@@', '--threads=3',
    '--urlRootLocation=/i3nternet/read', '--blockexternal', str(library)])
