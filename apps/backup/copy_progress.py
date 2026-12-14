"""Parse native rsync transfer progress without inspecting repository contents."""
import re


def parse_progress(line):
    match=re.match(r'\s*([\d,]+)\s+(\d+)%',line)
    if not match:return None
    return {'bytes_done':int(match[1].replace(',','')),
            'source_percent':min(1,int(match[2])/100)}
