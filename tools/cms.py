#!/usr/bin/env python3
"""Page texts edited in WordPress.

    python tools/cms.py extract   # HTML  -> data/cms-schema.json
    python tools/cms.py apply     # data/content.json -> HTML

The HTML stays the template. Any element carrying data-cms="section.name" is
an editable text; the WordPress plugin reads the field list this script
writes, shows the client one field per text, and the build writes her
wording back into the same elements. Design, structure and everything else
stay in code.

Marking an element
------------------
  data-cms="hero.title"         key; the part before the dot is the section
  data-cms-label="כותרת ראשית"  what the client sees beside the field
  data-cms-type="…"             text | long | para | lines | pairs (default text)
  data-cms-attr="content"       write into this attribute, not the element
  data-cms-fixed                lists only: the number of items cannot change
  data-cms-keyed                lists only: items follow their title, not their
                                place (see below)
  data-cms-item-labels="מונח|הסבר"
                                pairs only: what the editor calls the two parts
  data-cms-item-only            inside a list item: belongs to that item alone,
                                left out of a copy made for a new item
  data-cms-link                 inside a pairs item: the item's own link (see
                                "Links" below)
  data-cms-anchor               on an element with an id: offered as a link
                                target in the editor, named by its text
  data-cms-default="assets/…"   images only: the page's own image, shown when the
                                field is empty ("" = no image until one is set)
  data-cms-help="…"             a hint shown under the field in the editor
  data-cms-inline-links         para and list fields: every link is written out
                                as [[words|/address/]], so a paragraph can hold
                                several, each with its own address

  <section data-cms-section="hero" data-cms-section-label="באנר ראשי">
                                names a section in the editor
  <body data-cms-page="home" data-page-label="דף הבית">
                                makes the page editable at all

Types
-----
  text   one line
  long   one paragraph, written as typed (for attributes such as a meta
         description)
  para   paragraphs; a new line becomes <br>, and [[words]] become the
         element's existing link — so a link that opens a pop-up survives
         editing without the client ever seeing its markup
  lines  a list, one item per line, filling data-cms-slot="1" of each item
  pairs  a list of title + text, blank line between items, filling slots 1
         and 2 — cards, FAQ
  image  an <img>: its src, picked from the WordPress media library, and its
         alt unless the image is decorative (aria-hidden). The value is
         "path" or "path" + new line + "alt", the path from the site root; the build has
         downloaded a picked image into assets/img/ (tools/pull-from-wp.py)

Lists are updated in place: the first items keep their own markup (each card
its own icon, the first FAQ answer open), only the words change. An added
item is a copy of the last one; a removed item is dropped. data-cms-fixed
stops both, for lists whose layout depends on the count.

By default an item is matched by its place in the list. A keyed list matches
by title instead, then by text (a renamed item keeps its text), then by
place, so an item's own markup — its anchor id, a link that belongs to it —
stays with it when others are removed or reordered. A new item in a keyed
list gets empty ids; the page's own build step names them (the glossary's
anchors come from tools/build-glossary.py).

Links
-----
A pairs list that holds <template data-cms-link-template> (its first child)
gives every item an optional link: the element marked data-cms-link inside
the item, made from the template when the item has none. In the value it is
the item's last line:

    @@ link text | /import-regulation/#importer

URLs are kept from the site root, the way the editor picks them; the build
writes them relative to the page (../../import-regulation/#importer), since
the site may sit under a sub-path. extract also lists every page and its
named sections ("links" in the schema), for the editor's link picker.
"""

import html
import json
import os
import re
import sys
from urllib.parse import parse_qs, urljoin

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCHEMA = os.path.join(ROOT, 'data', 'cms-schema.json')
CONTENT = os.path.join(ROOT, 'data', 'content.json')

VOID = {'meta', 'input', 'img', 'br', 'link', 'hr', 'source'}
SECTION_FALLBACK = {'seo': 'תוצאות חיפוש בגוגל (SEO)', 'page': 'הגדרות העמוד'}
TYPE_HELP = {
    'text': '',
    'long': '',
    'para': 'שורה חדשה = ירידת שורה. טקסט בתוך [[ ]] הוא הקישור.',
    'lines': 'פריט בכל שורה.',
    'pairs': 'כותרת בשורה הראשונה והטקסט אחריה. שורה ריקה בין פריט לפריט.',
    'image': '',
    'toggle': '',
    'blocks': 'כל שורה היא פסקה. שורה שמתחילה ב־"- " היא סעיף ברשימה. קישור: [[המילים|כתובת]] (לאימייל mailto:..., לטלפון tel:+972...).',
}

MARK = re.compile(r'<([a-zA-Z][a-zA-Z0-9]*)\b[^>]*?\sdata-cms="([^"]+)"[^>]*>')


# ------------------------------------------------------------- html bits

def attr(tag, name):
    m = re.search(r'\s%s="([^"]*)"' % re.escape(name), tag)
    return html.unescape(m.group(1)) if m else None


def has_attr(tag, name):
    return re.search(r'\s%s(?:[\s>=/]|$)' % re.escape(name), tag) is not None


def element_end(src, start):
    """Index just past the element whose opening tag starts at `start`."""
    m = re.match(r'<([a-zA-Z][a-zA-Z0-9]*)\b[^>]*>', src[start:])
    name = m.group(1).lower()
    pos = start + m.end()
    if name in VOID or m.group(0).endswith('/>'):
        return pos
    depth = 1
    tag = re.compile(r'<(/?)%s\b[^>]*>' % name, re.I)
    while depth:
        t = tag.search(src, pos)
        if not t:
            raise ValueError(f'unclosed <{name}> at {start}')
        depth += -1 if t.group(1) else 1
        pos = t.end()
    return pos


def split_element(src, start):
    """(open_tag, inner, close_tag_start, end) for the element at `start`."""
    end = element_end(src, start)
    open_end = src.index('>', start) + 1
    close_start = src.rindex('</', open_end, end) if end > open_end else end
    return src[start:open_end], src[open_end:close_start], close_start, end


def children(inner):
    """Spans of the top-level elements inside `inner`, comments skipped."""
    out, pos = [], 0
    while True:
        m = re.compile(r'<!--.*?-->|<[a-zA-Z]', re.S).search(inner, pos)
        if not m:
            return out
        if m.group(0).startswith('<!--'):
            pos = m.end()
            continue
        end = element_end(inner, m.start())
        # A <template> is markup kept for later, not an item.
        if not inner.startswith('<template', m.start()):
            out.append((m.start(), end))
        pos = end


def plain(fragment):
    text = re.sub(r'<[^>]+>', '', fragment)
    return re.sub(r'\s+', ' ', html.unescape(text)).strip()


def para_value(fragment, inline_links=False, page_dir=''):
    """Inner HTML -> the text the client edits: <br> as a new line, links
    as [[words]] — or, where the field carries data-cms-inline-links, as
    [[words|/address/]] — every other tag dropped."""
    # Only <br> is a line break. A line break in the source is just where the
    # code was wrapped — the browser shows it as a space — so it is collapsed
    # first; otherwise the field would show a break the page does not have,
    # and saving it unchanged would turn it into a real one.
    s = re.sub(r'\s+', ' ', fragment)
    s = re.sub(r'\s*<br\s*/?>\s*', '\n', s, flags=re.I)
    if inline_links:
        s = re.sub(r'<a\b[^>]*\shref="([^"]*)"[^>]*>(.*?)</a>',
                   lambda m: '[[' + plain(m.group(2)) + '|' + site_url(html.unescape(m.group(1)), page_dir) + ']]',
                   s, flags=re.S)
    s = re.sub(r'<a\b[^>]*>(.*?)</a>', lambda m: '[[' + plain(m.group(1)) + ']]', s, flags=re.S)
    s = html.unescape(re.sub(r'<[^>]+>', '', s))
    return '\n'.join(l.strip() for l in s.split('\n')).strip()


TIME_RANGE = re.compile(r'(?<![\d:])(\d{1,2}:\d{2}\s*[–-]\s*\d{1,2}:\d{2})(?![\d:])')
# Sizes such as "9×12 ס״מ" (the pads): the same reversal turns them into 12×9.
DIMENSIONS = re.compile(r'(?<![\d.,×])(\d+(?:[.,]\d+)?(?:\s*×\s*\d+(?:[.,]\d+)?)+)(?![\d.,×])')


def ltr_ranges(escaped):
    """Hours typed as "9:00–17:00" read "17:00–9:00" in a right-to-left line:
    the browser lays the two numbers out right to left around the dash, and
    "9×12" turns into "12×9" the same way. Both are kept left to right;
    reading the text back strips the span, so it round-trips."""
    escaped = TIME_RANGE.sub(r'<span dir="ltr">\1</span>', escaped)
    escaped = DIMENSIONS.sub(r'<span dir="ltr">\1</span>', escaped)
    # "Private Label" never breaks between its two words (the client,
    # 19/11/2026). Same round trip: reading back drops the span.
    return KEEP_TOGETHER.sub(r'<span class="nowrap">\1</span>', escaped)


KEEP_TOGETHER = re.compile(r'(?<![\w-])(Private Label)(?![\w-])')


def ltr_text(fragment):
    """ltr_ranges() for HTML: only the text between tags, never inside a
    tag, a script, a title, a form option or a span already marked."""
    skip = re.compile(r'<(script|title|option|textarea)\b.*?</\1>'
                      r'|<span (?:dir="ltr"|class="nowrap")>.*?</span>|<[^>]+>', re.S)
    out, pos = [], 0
    for m in skip.finditer(fragment):
        out.append(ltr_ranges(fragment[pos:m.start()]))
        out.append(m.group(0))
        pos = m.end()
    out.append(ltr_ranges(fragment[pos:]))
    return ''.join(out)


def para_html(value, link_template=None, page_dir='', new_tab=False):
    """The client's text -> inner HTML. [[words|/address/]] is a link to that
    address (written relative to the page); plain [[words]] takes the
    element's existing link, if it has one."""
    lines = [l.strip() for l in value.replace('\r\n', '\n').split('\n')]
    out = []
    for line in lines:
        parts = re.split(r'\[\[(.+?)\]\]', line)
        buf = []
        for i, part in enumerate(parts):
            if i % 2 == 0:
                buf.append(ltr_ranges(html.escape(part, quote=False)))
            elif '|' in part:
                words, _, url = part.rpartition('|')
                href = page_href(url.strip(), page_dir) if url.strip() else None
                words = html.escape(words.strip(), quote=False)
                # Another site opens in a new tab, with no hold on this one.
                # (or every link, where the field says so: the privacy note in a
                # form, so the form is still there to finish)
                away = ' target="_blank" rel="noopener"' if href and (new_tab or re.match(r'https?://', href)) else ''
                buf.append(f'<a href="{html.escape(href, quote=True)}"{away}>{words}</a>' if href else words)
            elif link_template:
                buf.append(link_template[0] + html.escape(part, quote=False) + link_template[1])
            else:
                buf.append(html.escape(part, quote=False))
        out.append(''.join(buf))
    return '<br>'.join(out)


def slot_spans(item):
    """{slot number: (inner_start, inner_end)} within one list item."""
    out = {}
    for m in re.finditer(r'<[a-zA-Z][a-zA-Z0-9]*\b[^>]*\sdata-cms-slot="(\d+)"[^>]*>', item):
        tag, inner, close_start, _ = split_element(item, m.start())
        out[m.group(1)] = (m.start() + len(tag), close_start)
    return out


def fill_slots(item, values, page_dir=''):
    for slot in sorted(values, key=int, reverse=False):
        spans = slot_spans(item)
        if slot not in spans:
            continue
        a, b = spans[slot]
        item = item[:a] + para_html(values[slot], None, page_dir) + item[b:]
    return item


def renumber(item, n):
    """A copied item must not reuse the ids of the one it was copied from."""
    return re.sub(r'(\s(?:id|aria-controls|for)=")([^"]*?)(\d+)(")',
                  lambda m: f'{m.group(1)}{m.group(2)}{n}{m.group(4)}', item)


def strip_item_only(item):
    """Drop the parts marked data-cms-item-only, with the line each sat on."""
    while True:
        m = re.search(r'<[a-zA-Z][a-zA-Z0-9]*\b[^>]*\sdata-cms-item-only\b[^>]*>', item)
        if not m:
            return item
        start, end = m.start(), element_end(item, m.start())
        ws = re.search(r'\n[ \t]*$', item[:start])
        item = item[:ws.start() if ws else start] + item[end:]


def slot_text(item, slot):
    spans = slot_spans(item)
    return para_value(item[spans[slot][0]:spans[slot][1]]) if slot in spans else ''


def match_keyed(items, rows):
    """For each row, the index of the item it updates, or None for a new one."""
    old = [(slot_text(it, '1'), slot_text(it, '2')) for it in items]
    claim, used = [None] * len(rows), set()
    for part, slot in ((0, '1'), (1, '2')):
        for j, row in enumerate(rows):
            want = row.get(slot, '')
            if claim[j] is not None or not want:
                continue
            i = next((i for i, o in enumerate(old) if i not in used and o[part] == want), None)
            if i is not None:
                claim[j] = i
                used.add(i)
    for j in range(len(rows)):
        if claim[j] is None and j < len(items) and j not in used:
            claim[j] = j
            used.add(j)
    return claim


# ----------------------------------------------------------------- links

LINK_MARK = '@@'
LINK_EL = re.compile(r'<[a-zA-Z][a-zA-Z0-9]*\b[^>]*\sdata-cms-link\b[^>]*>')
LINK_TEMPLATE = re.compile(r'<template data-cms-link-template>(.*?)</template>', re.S)


def site_url(href, page_dir):
    """A page-relative href -> the same address from the site root."""
    if re.match(r'^(?:[a-z][a-z0-9+.-]*:|/)', href, re.I):
        return href
    full = urljoin('http://site/' + (page_dir + '/' if page_dir else ''), href)
    return full[len('http://site'):]


def page_href(url, page_dir):
    """A URL as typed or picked in the editor -> an href for this page, or
    None when it is not one a link may carry (javascript: and the like).

    Inside this page's folder the href is the short one ("glossary/#coa",
    "#contact-form" for this very page); anywhere else it climbs to the site
    root first. Either way a page saved unchanged comes back unchanged."""
    url = url.strip()
    # A full address pasted where a path was expected arrives as
    # "/https://…" (a slash in front, from the editor); and the site's own
    # full addresses must stay inside the site (16/11/2026 a FAQ link came out
    # as "../../https://goodfellow73.github.io/…").
    url = re.sub(r'^/+(?=https?:/)', '', url, flags=re.I)
    own = re.match(r'^https?:/+(?:goodfellow73\.github\.io/biogreen-site|(?:www\.)?bio-?green\.co\.il)(/.*)?$', url, re.I)
    if own:
        url = own.group(1) or '/'
    if re.match(r'^(?:https?://|mailto:|tel:|#)', url, re.I):
        return url
    if re.match(r'^[a-z][a-z0-9+.-]*:', url, re.I):
        return None
    path, hash_, frag = url.lstrip('/').partition('#')
    here = page_dir + '/' if page_dir else ''
    if path.startswith(here):
        rel = path[len(here):]
    else:
        rel = '../' * (page_dir.count('/') + 1) + path
    if not rel:
        return hash_ + frag if frag else './'
    return rel + hash_ + frag


def read_link(item, page_dir):
    """'text | url' for the item's link, or ''."""
    m = LINK_EL.search(item)
    if not m:
        return ''
    a = re.search(r'<a\b[^>]*\shref="([^"]*)"[^>]*>(.*?)</a>', item[m.start():element_end(item, m.start())], re.S)
    if not a:
        return ''
    text = plain(re.sub(r'<svg\b.*?</svg>', '', a.group(2), flags=re.S))
    return f'{text} | {site_url(html.unescape(a.group(1)), page_dir)}'


def set_link(item, link, template, page_dir):
    """Give the item this (text, url) link, or take its link away (None)."""
    m = LINK_EL.search(item)
    href = page_href(link[1], page_dir) if link and link[1] else None
    if not link or not link[0] or href is None:
        if m:
            start, end = m.start(), element_end(item, m.start())
            ws = re.search(r'\n[ \t]*$', item[:start])
            item = item[:ws.start() if ws else start] + item[end:]
        return item
    if m:
        start, end = m.start(), element_end(item, m.start())
        markup = item[start:end]
    elif template:
        # Straight after the last text, on its own line, indented like it.
        slots = [(s.start(), element_end(item, s.start()))
                 for s in re.finditer(r'<[a-zA-Z][a-zA-Z0-9]*\b[^>]*\sdata-cms-slot="\d+"[^>]*>', item)]
        if not slots:
            return item
        s_start, start = max(slots, key=lambda s: s[1])
        end = start
        indent = item[item.rfind('\n', 0, s_start) + 1:s_start]
        markup = '\n' + (indent if not indent.strip() else '') + template.strip()
    else:
        return item
    markup = re.sub(r'(<a\b[^>]*\shref=")[^"]*(")', lambda x: x.group(1) + html.escape(href, quote=True) + x.group(2),
                    markup, count=1)
    markup = re.sub(r'(<a\b[^>]*>)[^<]*', lambda x: x.group(1) + html.escape(link[0], quote=False), markup, count=1)
    return item[:start] + markup + item[end:]


def split_link(lines):
    """Lines of one pairs item -> (lines without the link line, (text, url) or None)."""
    if len(lines) > 1 and lines[-1].startswith(LINK_MARK):
        body = lines[-1][len(LINK_MARK):]
        text, _, url = body.rpartition('|')
        if not _:
            text, url = body, ''
        return lines[:-1], (text.strip(), url.strip())
    return lines, None


def site_links():
    """Every page of the site and its named places, for the link picker."""
    found = []
    for base, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in ('.git', '.github', 'tools', 'data', 'assets', 'a11y')]
        if 'index.html' not in files:
            continue
        rel = os.path.relpath(base, ROOT).replace(os.sep, '/')
        url = '/' if rel == '.' else f'/{rel}/'
        src = open(os.path.join(base, 'index.html'), encoding='utf-8').read()
        body = re.search(r'<body\b[^>]*>', src)
        name = attr(body.group(0), 'data-page-label') if body else None
        if not name:
            h1 = re.search(r'<h1\b[^>]*>(.*?)</h1>', src, re.S)
            name = plain(h1.group(1)) if h1 else url
        name = re.sub(r'^עמוד\s+', '', name)
        anchors = []
        for t in re.finditer(r'<[a-zA-Z][a-zA-Z0-9]*\b[^>]*\sid="([^"]+)"[^>]*>', src):
            tag, ident = t.group(0), t.group(1)
            if has_attr(tag, 'data-cms-anchor'):
                label = plain(split_element(src, t.start())[1])
            elif attr(tag, 'data-cms-section-label') and ident != 'hero':
                # "(…)" in a section label is a note for the editor, not a name.
                label = re.sub(r'\s*\(.*?\)', '', attr(tag, 'data-cms-section-label'))
            else:
                continue
            anchors.append({'url': f'{url}#{ident}', 'label': label})
        found.append({'url': url, 'label': name, 'anchors': anchors})
    found.sort(key=lambda p: (p['url'] != '/', p['url']))
    return found


# ---------------------------------------------------------------- images

def set_attr(tag, name, value):
    """The tag with attribute `name` set to `value` (added if missing)."""
    value = html.escape(value, quote=True)
    if re.search(r'\s%s="' % re.escape(name), tag):
        return re.sub(r'(\s%s=")[^"]*(")' % re.escape(name), lambda m: m.group(1) + value + m.group(2), tag, count=1)
    return re.sub(r'\s*/?>$', lambda m: f' {name}="{value}"' + m.group(0).lstrip(), tag, count=1)


def drop_attr(tag, name):
    return re.sub(r'\s%s(?:="[^"]*")?(?=[\s/>])' % re.escape(name), '', tag, count=1)


def src_attr(tag):
    """Where an image field keeps its file: src, or srcset on a <picture>'s
    <source> (the home hero's phone image, so a phone downloads only its own
    image, 03/12/2026)."""
    return 'srcset' if re.match(r'<source\b', tag) else 'src'


def read_image(tag, page_dir):
    """'path' or 'path\\nalt', path from the site root without its slash."""
    src = attr(tag, src_attr(tag)) or ''
    path = site_url(src, page_dir).lstrip('/') if src and not src.startswith('http') else src
    if has_attr(tag, 'hidden'):
        path = ''
    if attr(tag, 'aria-hidden') == 'true' or src_attr(tag) == 'srcset':
        return path
    alt = attr(tag, 'alt') or ''
    return path + (f'\n{alt}' if alt else '')


def write_image(tag, value, page_dir):
    """An image as picked in WordPress, already downloaded by the build into
    assets/img/ (or a full URL, before it is). Empty: the page's own image
    (data-cms-default), or none if the page had none."""
    lines = [l.strip() for l in value.replace('\r\n', '\n').split('\n')]
    path = lines[0] if lines else ''
    alt = lines[1] if len(lines) > 1 else None
    if not path:
        path = attr(tag, 'data-cms-default') or ''
    if not path:
        tag = drop_attr(tag, src_attr(tag))
        return tag if has_attr(tag, 'hidden') else re.sub(r'\s*/?>$', lambda m: ' hidden' + m.group(0).lstrip(), tag, count=1)
    if not re.match(r'^(?:https?://|assets/)', path):
        return tag                      # not an image the build made: leave the page's
    src = path if path.startswith('http') else page_href('/' + path, page_dir)
    tag = drop_attr(set_attr(tag, src_attr(tag), src), 'hidden')
    # A decorative image keeps alt="" whatever is typed; for the others, an
    # empty alt keeps the page's. A <source> has none (its <img> does).
    if attr(tag, 'aria-hidden') != 'true' and src_attr(tag) == 'src' and alt:
        tag = set_attr(tag, 'alt', alt)
    return tag


# ---------------------------------------------------------------- fields

def read_field(open_tag, inner, page_dir=''):
    kind = attr(open_tag, 'data-cms-type') or 'text'
    if kind == 'image':
        return read_image(open_tag, page_dir)
    if kind == 'toggle':
        return '1' if attr(open_tag, 'data-cms-class') in (attr(open_tag, 'class') or '').split() else '0'
    if kind == 'blocks':
        return read_blocks(inner, page_dir)
    target = attr(open_tag, 'data-cms-attr')
    if target:
        return re.sub(r'\s+', ' ', attr(open_tag, target) or '').strip()
    if kind in ('text', 'long'):
        return plain(inner)
    inline = has_attr(open_tag, 'data-cms-inline-links')
    if kind == 'para':
        return para_value(inner, inline, page_dir)
    items = [inner[a:b] for a, b in children(inner)]
    links = kind == 'pairs' and LINK_TEMPLATE.search(inner)
    rows = []
    for it in items:
        spans = slot_spans(it)
        get = lambda k: para_value(it[spans[k][0]:spans[k][1]], inline, page_dir) if k in spans else ''
        row = get('1') if kind == 'lines' else (get('1') + '\n' + get('2')).strip()
        link = read_link(it, page_dir) if links else ''
        rows.append(row + (f'\n{LINK_MARK} {link}' if link else ''))
    return ('\n' if kind == 'lines' else '\n\n').join(rows)


def read_blocks(inner, page_dir=''):
    """A run of paragraphs and bullet lists (a section of a legal page) ->
    the text the client edits: one paragraph per line, "- " before each
    bullet, a blank line between blocks; links as [[words|address]]."""
    out = []
    for a, b in children(inner):
        el = inner[a:b]
        tag, body, _, _ = split_element(el, 0)
        if re.match(r'<ul\b', tag):
            out.append('\n'.join('- ' + para_value(split_element(body[x:y], 0)[1], True, page_dir)
                                 for x, y in children(body)))
        else:
            out.append(para_value(body, True, page_dir).replace('\n', ' '))
    return '\n\n'.join(out)


def write_blocks(value, page_dir=''):
    """read_blocks() the other way: every line is a paragraph of its own,
    and lines that start with "-" (or "•") make a bullet list."""
    blocks, items = [], []

    def close_list():
        if items:
            blocks.append('<ul>\n' + ''.join(f'      <li>{li}</li>\n' for li in items) + '    </ul>')
            items.clear()

    for line in value.replace('\r\n', '\n').split('\n'):
        line = line.strip()
        if not line:
            continue
        bullet = re.match(r'^[-•]\s*(.*)$', line)
        if bullet:
            items.append(para_html(bullet.group(1), None, page_dir))
        else:
            close_list()
            blocks.append(f'<p>{para_html(line, None, page_dir)}</p>')
    close_list()
    return '\n    ' + '\n    '.join(blocks) + '\n  '


def write_toggle(open_tag, value):
    """A yes/no setting (a checkbox in WordPress): '1' puts the element's
    data-cms-class on it, anything else takes it off. The rest of the tag,
    other classes included, is left as it is."""
    flag = attr(open_tag, 'data-cms-class')
    classes = [c for c in (attr(open_tag, 'class') or '').split() if c != flag]
    if str(value).strip() == '1':
        classes.append(flag)
    new = html.escape(' '.join(classes), quote=True)
    if re.search(r'\sclass="', open_tag):
        if not new:
            return re.sub(r'\sclass="[^"]*"', '', open_tag, count=1)
        return re.sub(r'(\sclass=")[^"]*(")', lambda m: m.group(1) + new + m.group(2), open_tag, count=1)
    return re.sub(r'\s*(/?>)$', lambda m: f' class="{new}"{m.group(1)}', open_tag, count=1) if new else open_tag


def vimeo_player(url):
    """A Vimeo link as typed in WordPress (vimeo.com/ID, vimeo.com/ID/HASH,
    player.vimeo.com/video/ID?h=HASH) as the player address, always with
    dnt=1 (no tracking cookies) and autoplay=0: Kenrico's own Vimeo setting
    plays this video by itself, and only the address overrides it. Anything
    else: ''.
    Embeds only: the video stays on Vimeo (the pads guide, 30/12/2026)."""
    m = re.match(r'^(?:https?://)?(?:www\.)?(?:player\.)?vimeo\.com/(?:video/)?(\d+)(?:/([0-9a-f]+))?/?(?:\?(.*))?$',
                 url.strip(), re.I)
    if not m:
        return ''
    query = parse_qs(m.group(3) or '')
    h = m.group(2) or (query.get('h') or [''])[0]
    return f'https://player.vimeo.com/video/{m.group(1)}?' + (f'h={h}&' if re.fullmatch(r'[0-9a-f]+', h or '') else '') + 'dnt=1&autoplay=0'


def sync_titles(src):
    """An element with data-cms-title-from="KEY" (the pads guide's video)
    takes its title attribute from that field's text, after
    data-cms-title-prefix, so a renamed heading renames the player for
    screen readers too."""
    texts = {key: plain(inner) for key, _, _, _, _, _, inner in fields(src)}

    def fix(m):
        tag = m.group(0)
        key = attr(tag, 'data-cms-title-from')
        if not texts.get(key):
            return tag
        title = (attr(tag, 'data-cms-title-prefix') or '') + texts[key]
        return set_attr(tag, 'title', title)
    return re.sub(r'<[a-zA-Z]+\b[^>]*\sdata-cms-title-from="[^"]*"[^>]*>', fix, src)


def write_field(open_tag, inner, value, page_dir=''):
    """New (open_tag, inner) for the element, with `value` written in.
    page_dir is the page's folder from the site root ('' for the home page),
    for the links a pairs list may carry."""
    kind = attr(open_tag, 'data-cms-type') or 'text'
    if kind == 'image':
        return write_image(open_tag, value, page_dir), inner
    if kind == 'toggle':
        return write_toggle(open_tag, value), inner
    if kind == 'blocks':
        return open_tag, write_blocks(value, page_dir)
    target = attr(open_tag, 'data-cms-attr')
    if target:
        value = re.sub(r'\s+', ' ', value).strip()
        if has_attr(open_tag, 'data-cms-vimeo'):
            value = vimeo_player(value)
            if not value:
                return open_tag, inner      # not a Vimeo link: keep the page's
        new = html.escape(value, quote=True)
        return re.sub(r'(\s%s=")[^"]*(")' % re.escape(target),
                      lambda m: m.group(1) + new + m.group(2), open_tag, count=1), inner
    if kind in ('text', 'long'):
        text = html.escape(re.sub(r'\s+', ' ', value).strip(), quote=False)
        # A <title> (and an <option>) shows tags as text: no spans there.
        if re.match(r'<(?:title|option|textarea)\b', open_tag, re.I):
            return open_tag, text
        return open_tag, ltr_ranges(text)
    if kind == 'para':
        link = re.search(r'(<a\b[^>]*>).*?(</a>)', inner, re.S)
        return open_tag, para_html(value, (link.group(1), link.group(2)) if link else None, page_dir,
                                   has_attr(open_tag, 'data-cms-new-tab'))

    # lists, updated in place
    spans = children(inner)
    if not spans:
        return open_tag, inner
    items = [inner[a:b] for a, b in spans]
    if kind == 'lines':
        rows = [{'1': l.strip()} for l in value.replace('\r\n', '\n').split('\n') if l.strip()]
    else:
        rows = []
        for chunk in re.split(r'\n\s*\n', value.replace('\r\n', '\n').strip()):
            lines, link = split_link([l.strip() for l in chunk.split('\n') if l.strip()])
            if lines:
                rows.append({'1': lines[0], '2': '\n'.join(lines[1:]), 'link': link})
    if not rows:
        return open_tag, inner          # an emptied list is a mistake, not an instruction

    fixed = has_attr(open_tag, 'data-cms-fixed')
    if fixed:
        rows = rows[:len(items)] + [None] * (len(items) - len(rows))
    template = strip_item_only(items[-1])
    link_tpl = LINK_TEMPLATE.search(inner) if kind == 'pairs' else None

    def fill(item, row):
        item = fill_slots(item, {k: row[k] for k in ('1', '2') if k in row}, page_dir)
        if link_tpl:
            item = set_link(item, row.get('link'), link_tpl.group(1), page_dir)
        return item

    out = []
    if has_attr(open_tag, 'data-cms-keyed') and not fixed:
        blank = re.sub(r'(\sid=")[^"]*(")', r'\1\2', template)
        for row, i in zip(rows, match_keyed(items, rows)):
            out.append(fill(blank if i is None else items[i], row))
    else:
        for i, row in enumerate(rows):
            if i < len(items):
                out.append(items[i] if row is None else fill(items[i], row))
            else:
                out.append(renumber(fill(template, row), i + 1))

    lead = inner[:spans[0][0]]
    indent = lead[lead.rfind('\n'):] if '\n' in lead else lead
    tail = inner[spans[-1][1]:]
    tail = tail[tail.rfind('\n'):] if '\n' in tail else tail
    return open_tag, lead + indent.join(out) + tail


# ----------------------------------------------------------------- pages

def pages():
    """Every page whose <body> carries data-cms-page."""
    found = []
    for base, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in ('.git', '.github', 'tools', 'data', 'assets')]
        for f in files:
            if f != 'index.html':
                continue
            path = os.path.join(base, f)
            src = open(path, encoding='utf-8').read()
            body = re.search(r'<body\b[^>]*>', src)
            if body and attr(body.group(0), 'data-cms-page'):
                found.append((attr(body.group(0), 'data-cms-page'),
                              attr(body.group(0), 'data-page-label') or '', path))
    return sorted(found)


# The shared shell (the contact band at the foot of every page) is edited on
# the home page only: sync-shell copies it from index.html to every page, so
# its fields (data-cms-shared) belong to that page and no other.
SHELL_MASTER = 'home'


def own_field(open_tag, page_id):
    return page_id == SHELL_MASTER or not has_attr(open_tag, 'data-cms-shared')


def fields(src):
    """(key, label, type, fixed, start, open_tag, inner) for each marked element."""
    out = []
    for m in MARK.finditer(src):
        open_tag, inner, _, _ = split_element(src, m.start())
        out.append((m.group(2), attr(open_tag, 'data-cms-label') or m.group(2),
                    attr(open_tag, 'data-cms-type') or 'text',
                    has_attr(open_tag, 'data-cms-fixed'), m.start(), open_tag, inner))
    keys = [f[0] for f in out]
    dup = {k for k in keys if keys.count(k) > 1}
    if dup:
        sys.exit(f'cms: duplicate data-cms keys: {", ".join(sorted(dup))}')
    return out


def section_labels(src):
    labels = dict(SECTION_FALLBACK)
    for m in re.finditer(r'<[a-zA-Z]+\b[^>]*\sdata-cms-section="([^"]+)"[^>]*>', src):
        labels[m.group(1)] = attr(m.group(0), 'data-cms-section-label') or m.group(1)
    return labels


def page_dir(path):
    d = os.path.relpath(os.path.dirname(path), ROOT).replace(os.sep, '/')
    return '' if d == '.' else d


def extract():
    doc = {'pages': [], 'links': site_links()}
    for page_id, page_label, path in pages():
        src = open(path, encoding='utf-8').read()
        labels = section_labels(src)
        sections = {}
        for key, label, kind, fixed, _, open_tag, inner in fields(src):
            if not own_field(open_tag, page_id):
                continue
            sec = key.split('.', 1)[0]
            field = {'key': key, 'label': label, 'type': kind,
                     'value': read_field(open_tag, inner, page_dir(path)), 'help': TYPE_HELP.get(kind, '')}
            if fixed:
                count = len(children(inner))
                field['fixed'] = count
                field['help'] = (field['help'] + f' מספר הפריטים קבוע: {count}.').strip()
            if kind == 'pairs':
                parts = (attr(open_tag, 'data-cms-item-labels') or 'כותרת|טקסט').split('|')
                field['item_labels'] = [p.strip() for p in parts[:2]]
                if LINK_TEMPLATE.search(inner):
                    field['links'] = True
                # Links inside the texts (the FAQs): the editor shows an
                # answer field with a link button (plugin 1.11.0).
                if has_attr(open_tag, 'data-cms-inline-links'):
                    field['rich'] = True
            if kind == 'image':
                field['default'] = attr(open_tag, 'data-cms-default') or ''
                field['decorative'] = attr(open_tag, 'aria-hidden') == 'true'
            if attr(open_tag, 'data-cms-help'):
                field['help'] = (field['help'] + ' ' + attr(open_tag, 'data-cms-help')).strip()
            sections.setdefault(sec, {'id': sec, 'label': labels.get(sec, sec), 'fields': []})
            sections[sec]['fields'].append(field)
        # The page's own settings (on its <body>, so first in the HTML) go
        # last in the editor, after the texts.
        ordered = sorted(sections.values(), key=lambda s: s['id'] == 'page')
        doc['pages'].append({'id': page_id, 'label': page_label,
                             'file': os.path.relpath(path, ROOT).replace(os.sep, '/'),
                             'sections': ordered})
    with open(SCHEMA, 'w', encoding='utf-8', newline='\n') as f:
        json.dump(doc, f, ensure_ascii=False, indent=2)
        f.write('\n')
    n = sum(len(s['fields']) for p in doc['pages'] for s in p['sections'])
    print(f'cms: {n} editable texts on {len(doc["pages"])} page(s) -> data/cms-schema.json')


def apply():
    if not os.path.exists(CONTENT):
        print('cms: no data/content.json — the HTML is used as it stands.')
        return
    with open(CONTENT, encoding='utf-8') as f:
        content = json.load(f)
    changed = []
    for page_id, _, path in pages():
        values = content.get(page_id) or {}
        if not values:
            continue
        src = open(path, encoding='utf-8').read()
        before = src
        # Back to front, so earlier offsets stay valid as later ones change.
        for key, _, kind, _, start, open_tag, inner in reversed(fields(src)):
            if key not in values or values[key] is None or not own_field(open_tag, page_id):
                continue
            value = str(values[key])
            if not value.strip() and kind != 'image':
                continue            # an emptied field keeps the page's text
                                    # (an emptied image is the page's own one)
            if kind == 'toggle':
                # Only the opening tag: the element (the <body>) holds fields
                # already written above, and its old inner would undo them.
                src = src[:start] + write_toggle(open_tag, value) + src[start + len(open_tag):]
                continue
            new_open, new_inner = write_field(open_tag, inner, value, page_dir(path))
            end = element_end(src, start)
            close = src[start + len(open_tag) + len(inner):end]
            src = src[:start] + new_open + new_inner + close + src[end:]
        src = sync_titles(src)
        if src != before:
            open(path, 'w', encoding='utf-8', newline='\n').write(src)
            changed.append(os.path.relpath(path, ROOT).replace(os.sep, '/'))
    print('cms: texts from WordPress written to ' + (', '.join(changed) if changed else 'nothing — already current'))


if __name__ == '__main__':
    cmd = sys.argv[1] if len(sys.argv) > 1 else ''
    if cmd == 'extract':
        extract()
    elif cmd == 'apply':
        apply()
    else:
        sys.exit('usage: python tools/cms.py extract|apply')
