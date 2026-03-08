#!/usr/bin/env python3
"""Find '--' inside XML comments in a given file."""
import re, sys

path = sys.argv[1] if len(sys.argv) > 1 else "conf/dialplan/default/03_early_media_test.xml"
txt = open(path, encoding="utf-8", errors="replace").read()

# Find all comment bodies
for m in re.finditer(r'<!--(.*?)-->', txt, re.DOTALL):
    body = m.group(1)
    # In the body, find any '--' sequence (not counting the surrounding <!-- -->)
    inner_dashes = [i for i in range(len(body)-1) if body[i:i+2] == '--']
    if inner_dashes:
        line_start = txt[:m.start()].count('\n') + 1
        line_end   = txt[:m.end()].count('\n') + 1
        print(f"Comment at lines {line_start}-{line_end} has '--' at offsets: {inner_dashes[:5]}")
        snippet = body.strip()[:120].replace('\n', ' ')
        print(f"  Content: {snippet!r}")
