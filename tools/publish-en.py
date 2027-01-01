#!/usr/bin/env python3
"""Publish (or hold back) the English page for foreign brands.

Run from the site root, after every step that writes pages and before
build-seo.py (which leaves noindex pages out of the sitemap):
    python tools/publish-en.py

The client asked (01/01/2027) for the page to be ready but not published.
It is published by one switch in WordPress: "לפרסם את העמוד" on the page's
own content (the is-published class on its <body>, written by cms.py).

  off (the default)  the page is still reachable at its address, for a
                     preview, but carries noindex, nofollow (so build-seo
                     leaves it out of the sitemap), and the footer's
                     "English" link is hidden on every page;
  on                 the noindex goes, the page joins the sitemap, and the
                     "English" link shows in every footer.

The link is every element marked data-en-link (in index.html's footer,
copied to every page by sync-shell and the page builders).
"""

import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PAGE = os.path.join(ROOT, 'en', 'israel-importer', 'index.html')
SKIP = {'.git', '.github', 'tools', 'data', 'assets', 'a11y', 'node_modules'}
ROBOTS = '<meta name="robots" content="noindex, nofollow">'


def published(src):
    body = re.search(r'<body\b[^>]*>', src)
    cls = re.search(r'\sclass="([^"]*)"', body.group(0)) if body else None
    return bool(cls and 'is-published' in cls.group(1).split())


def set_robots(src, on):
    src = re.sub(r'\n?' + re.escape(ROBOTS), '', src)
    if not on:
        src = re.sub(r'(<meta name="description"[^>]*>)', lambda m: m.group(1) + '\n' + ROBOTS, src, count=1)
    return src


def set_links(src, on):
    def fix(m):
        tag = re.sub(r'\s+hidden(?=[\s>])', '', m.group(0))
        return tag if on else tag[:-1] + ' hidden>'
    return re.sub(r'<[a-zA-Z]+\b[^>]*\sdata-en-link\b[^>]*>', fix, src)


def write(path, old, new):
    if new != old:
        open(path, 'w', encoding='utf-8', newline='\n').write(new)
        return True
    return False


def main():
    if not os.path.exists(PAGE):
        print('publish-en: no English page')
        return
    src = open(PAGE, encoding='utf-8').read()
    on = published(src)
    changed = ['en/israel-importer/'] if write(PAGE, src, set_robots(src, on)) else []
    for base, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in SKIP]
        for f in files:
            if not f.endswith('.html'):
                continue
            path = os.path.join(base, f)
            old = open(path, encoding='utf-8').read()
            if 'data-en-link' in old and write(path, old, set_links(old, on)):
                changed.append(os.path.relpath(path, ROOT).replace(os.sep, '/'))
    print(f'publish-en: the English page is {"PUBLISHED" if on else "not published (noindex, link hidden)"}; '
          + (f'{len(changed)} file(s) updated' if changed else 'nothing to update'))


if __name__ == '__main__':
    main()
