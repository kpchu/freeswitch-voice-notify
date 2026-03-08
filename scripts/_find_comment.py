#!/usr/bin/env python3
"""Find the unclosed XML comment in freeswitch.xml.fsxml"""
import re

with open('/Users/chukimpo/Desktop/freeswitch2/logs/freeswitch.xml.fsxml') as f:
    lines = f.readlines()

content_to_7049 = ''.join(lines[:7050])
opens = [m.start() for m in re.finditer('<!--', content_to_7049)]
closes = [m.start() for m in re.finditer('-->', content_to_7049)]
print(f'Opens: {len(opens)}, Closes: {len(closes)}')
if len(opens) > len(closes):
    last_open = opens[len(closes)]  # first unclosed open
    line_no = content_to_7049[:last_open].count('\n') + 1
    print(f'Unclosed comment opens at line {line_no}:')
    snippet = content_to_7049[last_open:last_open+300]
    print(repr(snippet))
else:
    print("No unclosed comment found up to line 7049 in fsxml")
    # Check after 7049
    full = ''.join(lines)
    opens_f = [m.start() for m in re.finditer('<!--', full)]
    closes_f = [m.start() for m in re.finditer('-->', full)]
    print(f'Full file: Opens={len(opens_f)}, Closes={len(closes_f)}')
    # Find first unclosed
    depth = 0
    for o, c in zip(sorted(opens_f + closes_f), []):
        pass
