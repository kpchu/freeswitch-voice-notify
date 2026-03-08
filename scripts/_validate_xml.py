#!/usr/bin/env python3
"""Strictly validate XML files that would be loaded by FreeSWITCH."""
import os, sys
from xml.etree import ElementTree as ET

errors = []
ok_count = 0
for root, dirs, files in os.walk("conf"):
    for fn in sorted(files):
        if not fn.endswith(".xml"):
            continue
        path = os.path.join(root, fn)
        try:
            ET.parse(path)
            ok_count += 1
        except ET.ParseError as e:
            errors.append((path, str(e)))

print(f"Parsed {ok_count} XML files OK.")
if errors:
    print(f"\nXML ERRORS ({len(errors)}):")
    for path, err in errors:
        print(f"  {path}: {err}")
    sys.exit(1)
else:
    print("No XML parse errors found.")
