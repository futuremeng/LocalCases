import json
import sys

path = sys.argv[1]
prefix = sys.argv[2] if len(sys.argv) > 2 else '9.'
out = []
for line in open(path):
    line = line.strip()
    if not line:
        continue
    d = json.loads(line)
    if d['vers'].startswith(prefix) and not d.get('yanked'):
        out.append(d['vers'])
print(len(out), 'versions:', out[-25:])
