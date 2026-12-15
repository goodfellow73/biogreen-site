#!/usr/bin/env python3
"""Keep llms.txt's two lists in step with what is published in WordPress.

Run from the site root, after the pages are built:   python tools/build-llms.py

llms.txt (the client's text, 15/12/2026) tells AI assistants what Bio-Green
does and which pages matter. Everything in it is hers and stays as written,
except two lists, which follow WordPress (the client, 15/12/2026):

  "## ידע מקצועי"          the knowledge articles and the hand-built knowledge
                           pages (data/articles.json, data/knowledge-pages.json)
  "## חומרי גלם ומוצרים"   the published products (data/products.json)

A line already there is kept with her description. A page that is published
and not in the list yet is added at the end of its list (an article with its
card text). A link to a page that no longer exists is taken out (the line,
or just that link where a line names several).
"""

import json
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, 'llms.txt')
SITE = 'https://www.bio-green.co.il/'
LINK = re.compile(r'\[([^\]]+)\]\((https://www\.bio-green\.co\.il/[^)]*)\)')


def load(name):
    with open(os.path.join(ROOT, 'data', name), encoding='utf-8') as f:
        return json.load(f)


def exists(url):
    return os.path.exists(os.path.join(ROOT, url[len(SITE):], 'index.html'))


def page_heading(url):
    """The page's <h1> as plain text (a hand-built page has no title in data/)."""
    path = os.path.join(ROOT, url[len(SITE):], 'index.html')
    if not os.path.exists(path):
        return ''
    m = re.search(r'<h1\b[^>]*>(.*?)</h1>', open(path, encoding='utf-8').read(), re.S)
    return one_line(re.sub(r'<[^>]+>', ' ', m.group(1))) if m else ''


def one_line(text, limit=140):
    text = re.sub(r'\s+', ' ', text or '').strip()
    return text if len(text) <= limit else text[:limit].rsplit(' ', 1)[0].rstrip('.,;: ') + '…'


def knowledge_items():
    """(url, line) for every published knowledge page, newest article first."""
    out = []
    for a in sorted(load('articles.json').get('articles', []), key=lambda a: a.get('published') or '', reverse=True):
        url = f"{SITE}knowledge/{a['slug']}/"
        title = a.get('card_title') or a.get('title') or a['slug']
        desc = one_line(a.get('card_text') or a.get('description'))
        out.append((url, f'- [{title}]({url})' + (f': {desc}' if desc else '')))
    for p in load('knowledge-pages.json').get('pages', []):
        url = f"{SITE}knowledge/{p['slug']}/"
        out.append((url, f"- [{p.get('title') or page_heading(url) or p['slug']}]({url})"))
    return [(u, l) for u, l in out if exists(u)]


def product_items():
    return [(f"{SITE}products/{p['slug']}/", f"- [{p['name']}]({SITE}products/{p['slug']}/)")
            for p in load('products.json')['products'] if p.get('published', True)
            if exists(f"{SITE}products/{p['slug']}/")]


def update(lines, title, items):
    """The section under '## title' with its list kept in step with items."""
    try:
        start = lines.index(f'## {title}')
    except ValueError:
        return lines, 0, 0
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith('## ')), len(lines))
    body = lines[start + 1:end]
    kept, removed = [], 0
    for line in body:
        links = LINK.findall(line)
        dead = [u for _, u in links if not exists(u)]
        if not dead:
            kept.append(line)
            continue
        removed += len(dead)
        if len(dead) == len(links):
            continue                      # the whole line was about pages now gone
        for words, u in links:
            if u in dead:
                line = re.sub(r',?\s*\[' + re.escape(words) + r'\]\(' + re.escape(u) + r'\)', '', line)
        kept.append(line.replace(': ,', ':'))
    present = {u for line in kept for _, u in LINK.findall(line)}
    new = [line for u, line in items if u not in present]
    # New items go after the last list line, before any blank lines that end the section.
    last = max((i for i, l in enumerate(kept) if l.startswith('- ')), default=len(kept) - 1)
    kept = kept[:last + 1] + new + kept[last + 1:]
    return lines[:start + 1] + kept + lines[end:], len(new), removed


def main():
    if not os.path.exists(OUT):
        print('llms: no llms.txt, nothing to keep in step')
        return
    old = open(OUT, encoding='utf-8').read()
    lines = old.split('\n')
    report = []
    for title, items in (('ידע מקצועי', knowledge_items()), ('חומרי גלם ומוצרים', product_items())):
        lines, added, removed = update(lines, title, items)
        if added or removed:
            report.append(f'{title}: +{added} -{removed}')
    text = '\n'.join(lines)
    if text != old:
        with open(OUT, 'w', encoding='utf-8', newline='\n') as f:
            f.write(text)
    print('llms: ' + ('; '.join(report) if report else 'lists already current'))


if __name__ == '__main__':
    main()
