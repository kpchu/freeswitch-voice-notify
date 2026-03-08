#!/usr/bin/env python3
"""Scan conf/ for XML files with unbalanced comment tags."""
import os

issues = []
for root, dirs, files in os.walk("conf"):
    for fn in files:
        if not fn.endswith(".xml"):
            continue
        path = os.path.join(root, fn)
        try:
            txt = open(path, encoding="utf-8", errors="replace").read()
        except Exception as e:
            print(f"ERROR reading {path}: {e}")
            continue
        o = txt.count("<!--")
        c = txt.count("-->")
        if o != c:
            issues.append((path, o, c))

if issues:
    for path, o, c in issues:
        print(f"MISMATCH  open={o}  close={c}  {path}")
else:
    print("No unbalanced XML comments found in conf/")
