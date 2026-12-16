#!/usr/bin/env python3
"""Pull products from a headless WordPress install into data/products.json.

    python tools/pull-from-wp.py

Configuration comes from the environment (GitHub repo secrets in CI):

    WP_URL              https://cms.example.com        (required)
    WP_USER             an editor's username           (optional)
    WP_APP_PASSWORD     that user's application password (optional)

Without credentials it reads the public REST API, which is enough when the
`product` post type is public.

WordPress is an EDITOR here, never a runtime dependency. This script runs at
build time only, and it downloads every image into assets/img/ so the published
site never requests anything from the WordPress host. If the site were to fetch
from WordPress in the browser we would lose the three things the static build
exists for: speed, security, and a catalogue search engines can read.

It also writes data/product-pages/<slug>.json — the eight-tab product page —
but only for products that carry page copy in WordPress. A product with no page
copy is left exactly as it is, so hand-authored pages survive until their
content is moved across.
"""

import base64
import hashlib
import io
import json
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IMG_DIR = os.path.join(ROOT, 'assets', 'img')
OUT = os.path.join(ROOT, 'data', 'products.json')
PAGE_DIR = os.path.join(ROOT, 'data', 'product-pages')

# Which WordPress upload each image in assets/img/ was made from. WordPress
# never changes an upload in place — replacing or editing a photo gives it a
# new URL — so an image whose URL matches the one recorded here is already
# in the repo exactly as it should be, and is not downloaded again. On a
# shared host that is most of what a build used to cost: every photo, on
# every save.
SOURCES = os.path.join(ROOT, 'data', 'image-sources.json')
PLACEHOLDER_IMAGE = 'assets/img/placeholder-product.jpg'   # a product with no photo yet
try:
    with open(SOURCES, encoding='utf-8') as _f:
        _seen_sources = json.load(_f)
except (OSError, ValueError):
    _seen_sources = {}
_used_sources = {}

WP_URL = (os.environ.get('WP_URL') or '').rstrip('/')
WP_USER = os.environ.get('WP_USER') or ''
WP_PASS = os.environ.get('WP_APP_PASSWORD') or ''

TONES = {'natural', 'reg', 'commercial', 'neutral', 'sand'}
MAX_IMAGE_WIDTH = 900          # product shots are never shown larger than this
WEBP_QUALITY = 80         # WebP for every image from WordPress (03/12/2026)


def die(msg):
    sys.exit('pull-from-wp: ' + msg)


# Waits between attempts. A shared host answers 504 when a request queues
# behind others for too long — which is exactly what happens while an editor
# saves several products in a row and each save sets off a build. Those clear
# within seconds, so a build that waits briefly and asks again succeeds, where
# failing outright meant a false-alarm email for an edit that was fine.
RETRY_WAITS = (5, 15, 30)
TRANSIENT = {429, 500, 502, 503, 504}


# IPv4 only. The WordPress host (Hostinger's CDN) has IPv6 addresses too, and
# GitHub's build machines have no IPv6 route: builds failed now and then with
# "[Errno 101] Network is unreachable" (03/12 and 16/12/2026).
_getaddrinfo = socket.getaddrinfo


def _ipv4_only(host, port, family=0, *args, **kwargs):
    return _getaddrinfo(host, port, socket.AF_INET, *args, **kwargs)


socket.getaddrinfo = _ipv4_only


def fetch(req, timeout):
    """urlopen with retries on the failures that pass on their own.

    A 4xx other than 429 is never retried: asking again cannot fix a missing
    endpoint or a refused password.
    """
    for attempt, wait in enumerate((0,) + RETRY_WAITS):
        if wait:
            print(f'  WordPress was slow to answer — retrying in {wait}s '
                  f'(attempt {attempt + 1} of {len(RETRY_WAITS) + 1})')
            time.sleep(wait)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code not in TRANSIENT or attempt == len(RETRY_WAITS):
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if attempt == len(RETRY_WAITS):
                raise


def fresh(url):
    """`url` made uncacheable.

    Hostinger runs LiteSpeed Cache, which kept the page-texts endpoint for a
    week (Cache-Control: max-age=604800) and is not told when those texts are
    saved — so every build after the first was handed the same old copy and
    the client's edits never reached the site. A query string unique to this
    run is a different cache key, so the answer always comes from WordPress
    itself; the header asks any cache in between to revalidate as well.
    """
    return f'{url}{"&" if "?" in url else "?"}_build={int(time.time())}'


NO_CACHE = {'Accept': 'application/json', 'Cache-Control': 'no-cache', 'Pragma': 'no-cache'}


def api(path, optional=False, **params):
    """GET /wp-json/wp/v2/<path>. optional=True answers None, rather than
    stopping the build, when the route does not exist: a feature of a newer
    plugin than the one installed."""
    if not WP_URL:
        die('WP_URL is not set.')
    url = f'{WP_URL}/wp-json/wp/v2/{path}'
    if params:
        url += '?' + urllib.parse.urlencode(params)
    url = fresh(url)

    req = urllib.request.Request(url, headers=dict(NO_CACHE))
    if WP_USER and WP_PASS:
        token = base64.b64encode(f'{WP_USER}:{WP_PASS}'.encode()).decode()
        req.add_header('Authorization', 'Basic ' + token)

    # A failure here stops the run before anything is committed, so the
    # published site stays exactly as it was.
    try:
        return json.loads(fetch(req, timeout=30).decode('utf-8'))
    except urllib.error.HTTPError as e:
        if e.code in TRANSIENT:
            die(f'{url} kept returning HTTP {e.code} after '
                f'{len(RETRY_WAITS) + 1} attempts — the WordPress server is '
                f'overloaded or down. Nothing was published; the site is '
                f'unchanged and the next save in WordPress will try again.')
        if e.code in (401, 403):
            die(f'{url} returned HTTP {e.code}: WordPress refused the request.')
        if e.code == 404 and optional:
            return None
        die(f'{url} returned HTTP {e.code}. Check that the BioGreen plugin is '
            f'active — it registers this endpoint.')
    except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
        die(f'cannot reach {url} after {len(RETRY_WAITS) + 1} attempts: '
            f'{getattr(e, "reason", e)}')


def clean(html):
    """WordPress returns rendered HTML even for plain fields."""
    if not html:
        return ''
    text = re.sub(r'<[^>]+>', '', str(html))
    for a, b in [('&amp;', '&'), ('&quot;', '"'), ('&#039;', "'"),
                 ('&lt;', '<'), ('&gt;', '>'), ('&nbsp;', ' ')]:
        text = text.replace(a, b)
    return text.strip()


def grab_image(url, slug, prefix='product', max_width=None):
    """Download an image into assets/img/ and return its repo-relative path.

    The editor will upload whatever their camera produced. Resizing here is what
    keeps a 4 MB photo from reaching the site.
    """
    if not url:
        return None

    # WebP, whatever was uploaded: a quarter of a JPEG's weight or less at the
    # same look, and every browser shows it (PageSpeed, 03/12/2026). The name
    # carries a fingerprint of the upload (the CMS images already have one in
    # their slug), so a replaced photo gets a new address and can be cached
    # for long; the file it replaces is deleted.
    tag = '' if prefix == 'cms' else '-' + hashlib.sha1(url.encode('utf-8')).hexdigest()[:8]
    name = f'{prefix}-{slug}{tag}.webp'
    dest = os.path.join(IMG_DIR, name)
    if prefix != 'cms':
        old = re.compile(rf'^{re.escape(prefix)}-{re.escape(slug)}(?:-[0-9a-f]{{8}})?\.(?:jpe?g|png|webp)$')
        for other in os.listdir(IMG_DIR):
            if other != name and old.match(other):
                os.remove(os.path.join(IMG_DIR, other))
                print(f'  removed replaced image {other}')
    rel = f'assets/img/{name}'

    if _seen_sources.get(rel) == url and os.path.exists(dest):
        _used_sources[rel] = url
        print(f'  image {name}  unchanged, not downloaded')
        return rel
    source = url

    # WordPress keeps the uploaded filename, so a photo saved as
    # "אבקת-אננס.png" arrives with Hebrew in its URL, and urllib cannot put
    # that on the wire. Percent-encode the path; '%' is left alone so a URL
    # WordPress already encoded is not encoded twice.
    parts = urllib.parse.urlsplit(url)
    url = urllib.parse.urlunsplit(parts._replace(
        path=urllib.parse.quote(parts.path, safe='/%')))

    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'biogreen-build'})
        blob = fetch(req, timeout=60)
    except Exception as e:
        die(f'could not download {url}: {e}')

    try:
        from PIL import Image
    except ImportError:
        # Still better to ship the original than to fail the build.
        with open(dest, 'wb') as f:
            f.write(blob)
        print(f'  ! Pillow missing — saved {name} unoptimised '
              f'({len(blob)/1024:.0f} KB)')
        _used_sources[rel] = source
        return rel

    im = Image.open(io.BytesIO(blob))
    # Transparency is kept (WebP has it); everything else becomes plain RGB.
    im = im.convert('RGBA') if im.mode in ('RGBA', 'P', 'LA') else im.convert('RGB')
    save_args = {'quality': WEBP_QUALITY, 'method': 6}
    fmt = 'WEBP'

    width = max_width or MAX_IMAGE_WIDTH
    if im.width > width:
        h = round(im.height * width / im.width)
        im = im.resize((width, h), Image.LANCZOS)

    im.save(dest, fmt, **save_args)
    print(f'  image {name}  {im.width}x{im.height}  '
          f'{os.path.getsize(dest)/1024:.0f} KB (was {len(blob)/1024:.0f} KB)')
    _used_sources[rel] = source
    return rel


def field(post, *names):
    """Read a value from ACF or from plain post meta, whichever is present."""
    acf = post.get('acf') or {}
    meta = post.get('meta') or {}
    for n in names:
        for src in (acf, meta):
            if n in src and src[n] not in ('', None, []):
                v = src[n]
                return v[0] if isinstance(v, list) and v else v
    return ''


# --------------------------------------------------------------- page content

# The eight tabs are the same on every product page; only their contents differ.
TABS = [
    ('description', 'תיאור'),
    ('audience',    'למי מתאים'),
    ('benefits',    'יתרונות'),
    ('usage',       'הוראות שימוש'),
    ('ingredients', 'רכיבים ומידע'),
    ('kosher',      'כשרות ואישורים'),
    ('label',       'תווית'),
    ('faq',         'שאלות נפוצות'),
]

PROSE_TABS = {'description', 'audience', 'usage', 'ingredients', 'kosher'}

# Read from the sprite rather than hard-coded, so adding an icon to index.html
# is all it takes to make it usable from WordPress.
with open(os.path.join(ROOT, 'index.html'), encoding='utf-8') as _f:
    SPRITE_ICONS = set(re.findall(r'id="i-([a-z0-9-]+)"', _f.read()))


def blocks_from_text(raw):
    """Parse a textarea into title/body pairs.

    Items are separated by a blank line; the first line of each is the title and
    the rest is the body:

        ספיגה עוצמתית עד פי 185
        הפורמולה מבוססת על טכנולוגיית…

        זמינות ל-24 שעות
        הטכנולוגיה מאפשרת…

    One field instead of two dozen numbered ones, and no ACF Pro repeater.
    """
    out = []
    for chunk in re.split(r'\n\s*\n', (raw or '').replace('\r\n', '\n').strip()):
        lines = [l.strip() for l in chunk.split('\n') if l.strip()]
        if not lines:
            continue
        out.append({'title': lines[0], 'text': ' '.join(lines[1:])})
    return out


def build_page(post, slug, name):
    """Assemble data/product-pages/<slug>.json, or None if WP has no page copy
    — in which case build-product-pages.py builds a basic page instead."""
    if not clean(field(post, 'page_lede')):
        return None

    icons = []
    for i in range(1, 7):
        f = clean(field(post, f'hero_icon_{i}'))
        if not f:
            continue
        if not os.path.exists(os.path.join(ROOT, 'assets', 'icons', 'product', f)):
            die(f"'{slug}' references a product icon that is not in the repo: {f}")
        icons.append({'file': f, 'alt': clean(field(post, f'hero_icon_{i}_alt')) or f})

    tabs = []
    for tid, label in TABS:
        heading = clean(field(post, f'tab_{tid}_heading'))
        blocks = []

        if tid in PROSE_TABS:
            body = field(post, f'tab_{tid}_body')
            # An emptied visual editor still saves "<p>&nbsp;</p>", which is
            # markup, not copy.
            if body and clean(body).replace('\xa0', '').strip():
                blocks.append({'type': 'html', 'value': str(body)})

            # Numbered cards — the "evolution" treatment on the description tab.
            steps = blocks_from_text(field(post, f'tab_{tid}_steps'))
            if steps:
                block = {'type': 'steps', 'items': steps}
                title = clean(field(post, f'tab_{tid}_steps_title'))
                if title:
                    block['title'] = title
                blocks.append(block)

            # Highlight boxes. A title may open with "!" for the amber warning
            # variant — how the allergen box is marked — and with
            # "[icon-name]" for the badge icon beside it.
            for n in blocks_from_text(field(post, f'tab_{tid}_notes')):
                title, tone, icon = n['title'].strip(), None, None
                if title.startswith('!'):
                    title, tone = title.lstrip('!').strip(), 'warn'
                m = re.match(r'\[([a-z0-9-]+)\]\s*(.*)$', title)
                if m:
                    icon, title = m.group(1), m.group(2).strip()
                    if icon not in SPRITE_ICONS:
                        die(f"'{slug}' tab '{tid}': no icon named '{icon}' in the "
                            f"sprite. Available: {', '.join(sorted(SPRITE_ICONS))}")
                block = {'type': 'note', 'title': title, 'text': n['text']}
                if icon:
                    block['icon'] = icon
                if tone:
                    block['tone'] = tone
                blocks.append(block)

        if tid == 'usage':
            n_title = clean(field(post, 'tab_usage_notice_title'))
            if n_title:
                items = [l.strip() for l in
                         str(field(post, 'tab_usage_notice_items') or '').split('\n')
                         if l.strip()]
                blocks.append({
                    'type': 'notice', 'title': n_title,
                    'text': clean(field(post, 'tab_usage_notice_text')),
                    'items': items,
                    'footer': clean(field(post, 'tab_usage_notice_footer')),
                })

        if tid == 'benefits':
            items = blocks_from_text(field(post, 'tab_benefits_items'))
            if items:
                blocks.append({'type': 'cards', 'items': items})

        if tid == 'faq':
            items = [{'q': b['title'], 'a': b['text']}
                     for b in blocks_from_text(field(post, 'tab_faq_items'))]
            if items:
                blocks.append({'type': 'faq', 'items': items})

        if tid == 'label':
            url = field(post, 'tab_label_image')
            if isinstance(url, dict):              # ACF image field returns an object
                url = url.get('url')
            alt = clean(field(post, 'tab_label_alt')) or f'תווית {name}'
            src = grab_image(url, f'{slug}-label') if url else None
            blocks.append({'type': 'image', 'src': src, 'alt': alt,
                           'placeholder': 'צילום תווית המוצר באיכות גבוהה'})

        if not heading and not blocks:
            continue                                # skip a tab WordPress left empty
        tabs.append({'id': tid, 'label': label,
                     'heading': heading or label, 'blocks': blocks})

    return {
        'slug': slug,
        'subtitle': clean(field(post, 'page_subtitle')),
        'tagline': clean(field(post, 'page_tagline')),
        'lede': clean(field(post, 'page_lede')),
        'seoTitle': clean(field(post, 'page_seo_title')),
        'metaDescription': clean(field(post, 'page_meta_description')),
        'heroIcons': icons,
        'tabs': tabs,
        'quote': {
            'heading': clean(field(post, 'quote_heading')) or f'רוצים לקבל הצעת מחיר ל{name}?',
            'sub': clean(field(post, 'quote_sub'))
                   or 'השאירו פרטים ונחזור אליכם עם מידע נוסף והצעת מחיר.',
            # The consent box, button and privacy line are the same on every
            # product page: build-product-pages.py's FORM.
        },
    }


def main():
    print(f'Reading products from {WP_URL}')

    terms = api('product_category', per_page=100)
    categories = [{'id': t['slug'], 'label': clean(t['name'])} for t in terms]
    by_term_id = {t['id']: t['slug'] for t in terms}

    # Only the featured image is embedded. _embed=1 also has WordPress fetch
    # and serialise the author and every term link, which nothing here reads.
    posts = api('product', per_page=100, status='publish', _embed='wp:featuredmedia')
    if not isinstance(posts, list):
        die('unexpected response shape for the product list.')
    if not posts:
        # Refusing here is deliberate: a misconfigured endpoint should not be
        # able to silently empty the catalogue on the live site.
        die('WordPress returned zero published products. Refusing to overwrite '
            'the catalogue — fix the endpoint, or unpublish products one by one '
            'if that is really intended.')

    products, pages = [], []
    catalog_place = {}
    for p in posts:
        slug = urllib.parse.unquote(p.get('slug') or '')
        name = clean((p.get('title') or {}).get('rendered'))
        if not slug or not name:
            die(f'post {p.get("id")} has no slug or title.')

        # A Hebrew title gives WordPress a Hebrew slug, which it percent-encodes.
        # That string would become the public URL and the data filename, so it
        # cannot be used — but refusing the whole build over it meant one new
        # product froze every other edit too, and the editor saving it had no
        # idea why nothing changed. Use product-<id> instead, which is what
        # plugin 1.4.0 writes into WordPress itself, so the two agree.
        if not re.fullmatch(r'[a-z0-9-]+', slug):
            fallback = f'product-{p.get("id")}'
            print(f"  note: '{name}' has the slug '{slug}'; publishing it as "
                  f"/products/{fallback}/. Set an English slug in WordPress for "
                  f"a nicer address.")
            slug = fallback

        term_ids = (p.get('product_category') or [])
        cat = by_term_id.get(term_ids[0]) if term_ids else None
        if not cat:
            die(f"'{slug}' has no product_category assigned.")

        media = ((p.get('_embedded') or {}).get('wp:featuredmedia') or [{}])[0]
        src = media.get('source_url')
        if src:
            image = grab_image(src, slug)
            alt = clean(field(p, 'image_alt')) or clean(media.get('alt_text')) or name
        else:
            # A product may go up before its photo (the client, 03/12/2026):
            # the site's quiet placeholder, decorative (the name is right
            # beside it), until a featured image is set in WordPress.
            image, alt = PLACEHOLDER_IMAGE, ''
            print(f"  '{slug}' has no featured image yet: shown with the placeholder")

        labels = []
        for i in (1, 2, 3):
            text = clean(field(p, f'label_{i}_text'))
            if not text:
                continue
            tone = (clean(field(p, f'label_{i}_tone')) or 'natural').lower()
            if tone not in TONES:
                die(f"'{slug}' label {i} has tone '{tone}'. "
                    f"Allowed: {', '.join(sorted(TONES))}.")
            labels.append({'text': text, 'tone': tone})

        benefits = [clean(field(p, f'benefit_{i}')) for i in (1, 2, 3)]
        benefits = [b for b in benefits if b]

        order = field(p, 'featured_order')
        try:
            # An unset integer meta comes back from WordPress as 0, not ''.
            featured = int(order) if str(order).strip() else None
            if featured == 0:
                featured = None
        except ValueError:
            die(f"'{slug}' has a non-numeric featured_order: {order!r}")

        # Place in the catalogue (plugin 1.12.0). 0 or empty: unnumbered.
        try:
            place = int(field(p, 'catalog_order') or 0) or None
        except (TypeError, ValueError):
            place = None
        catalog_place[slug] = place

        products.append({
            'slug': slug, 'name': name, 'category': cat,
            'image': image, 'imageAlt': alt,
            'labels': labels, 'benefits': benefits,
            'featured': featured, 'published': True,
        })
        print(f'  {slug:24} {name}')

        # Page content is optional: a product can exist in the catalogue without
        # a page of its own, exactly as it does today.
        page = build_page(p, slug, name)
        if page:
            os.makedirs(PAGE_DIR, exist_ok=True)
            with open(os.path.join(PAGE_DIR, slug + '.json'), 'w',
                      encoding='utf-8', newline='\n') as f:
                json.dump(page, f, ensure_ascii=False, indent=2)
                f.write('\n')
            print(f'  {"":24} page: {len(page["tabs"])} tabs, '
                  f'{len(page["heroIcons"])} icons')
            pages.append(slug)

    # The client's order (19/11/2026): numbered products first, 1 at the top;
    # the rest after them in WordPress's own order, newest first. Every filter
    # tab shows this order, since the catalogue is built from this list.
    products = [p for _, p in sorted(enumerate(products), key=lambda ip: (
        catalog_place.get(ip[1]['slug']) is None, catalog_place.get(ip[1]['slug']) or 0, ip[0]))]

    seen = set()
    for p in products:
        if p['slug'] in seen:
            die(f"duplicate slug '{p['slug']}'.")
        seen.add(p['slug'])

    featured = sorted([p for p in products if p['featured']], key=lambda p: p['featured'])
    if len(featured) != 3:
        print(f'  note: {len(featured)} products carry a featured_order; '
              f'the home page grid is built for 3.')

    used = {p['category'] for p in products}
    categories = [c for c in categories if c['id'] in used]

    existing = {}
    if os.path.exists(OUT):
        with open(OUT, encoding='utf-8') as f:
            existing = json.load(f)

    doc = {
        '_readme': existing.get('_readme', []),
        '_source': f'Generated by tools/pull-from-wp.py from {WP_URL}. '
                   f'Edit products in WordPress, not here.',
        'categories': categories,
        'products': products,
    }
    with open(OUT, 'w', encoding='utf-8', newline='\n') as f:
        json.dump(doc, f, ensure_ascii=False, indent=2)
        f.write('\n')

    # Before the image list is written: articles and page heroes have images too.
    pull_articles()
    pull_content()

    # Only images this run used, so a deleted product's entry goes with it.
    with open(SOURCES, 'w', encoding='utf-8', newline='\n') as f:
        json.dump(dict(sorted(_used_sources.items())), f, ensure_ascii=False, indent=2)
        f.write('\n')

    # A product deleted in WordPress has to take its page copy with it.
    # WordPress is the whole truth here, so anything left over in
    # data/product-pages is for a product that no longer exists — and the page
    # generator refuses to run while a page JSON has no product, which would
    # freeze the site at its last good build instead of publishing the deletion.
    live = {p['slug'] for p in products}
    for name in sorted(os.listdir(PAGE_DIR)):
        if not name.endswith('.json') or name[:-5] in live:
            continue
        os.remove(os.path.join(PAGE_DIR, name))
        print(f'  removed page copy for deleted product: {name[:-5]}')

    print(f'\n{len(products)} products, {len(categories)} categories -> data/products.json')
    print('Now run: python tools/cms.py apply && python tools/build-products.py')


def pull_content():
    """Page texts edited in WordPress -> data/content.json (see tools/cms.py).

    A plugin older than 1.5.0 has no such endpoint; the build then keeps the
    texts already in the HTML instead of failing over a feature not in use.
    """
    url = fresh(f'{WP_URL}/wp-json/biogreen/v1/content')
    req = urllib.request.Request(url, headers=dict(NO_CACHE, **{'User-Agent': 'biogreen-build'}))
    try:
        data = json.loads(fetch(req, timeout=30).decode('utf-8'))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            print('page texts: not available yet (plugin 1.5.0 or later needed) — '
                  'the texts in the HTML are kept')
            return
        die(f'{url} returned HTTP {e.code} while reading page texts.')
    except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
        die(f'cannot read page texts from {url}: {getattr(e, "reason", e)}')

    if not isinstance(data, dict):
        die(f'{url} did not return an object of pages.')
    localise_images(data)
    path = os.path.join(ROOT, 'data', 'content.json')
    with open(path, 'w', encoding='utf-8', newline='\n') as f:
        json.dump(data, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write('\n')
    n = sum(len(v) for v in data.values() if isinstance(v, dict))
    print(f'page texts: {n} edited in WordPress, on {len(data)} page(s) -> data/content.json')


HERO_WIDTH = 1600     # a hero spans the page; product shots stop at MAX_IMAGE_WIDTH
# Wider where the image fills the screen: the home hero is the background of
# the whole opening on a computer (19/11/2026), sharp on wide screens too; the
# phone version is shown at most ~430px wide, three times over.
IMAGE_WIDTHS = {('home', 'hero.image'): 2400, ('home', 'hero.image_mobile'): 1400}


def localise_images(data):
    """Images picked in "תוכן העמודים" arrive as WordPress URLs; the site
    serves its own resized copy, so the value becomes its path.

    The file name carries a fingerprint of the URL: a replaced image gets a
    new name, so no browser or CDN keeps showing the old one, and the old file
    is deleted. Which fields are images comes from data/cms-schema.json.
    """
    schema = json.load(open(os.path.join(ROOT, 'data', 'cms-schema.json'), encoding='utf-8'))
    images = {(p['id'], f['key']) for p in schema['pages'] for s in p['sections']
              for f in s['fields'] if f['type'] == 'image'}
    for page, values in data.items():
        if not isinstance(values, dict):
            continue
        for key, value in values.items():
            if (page, key) not in images or not isinstance(value, str):
                continue
            lines = value.replace('\r\n', '\n').split('\n')
            url = lines[0].strip()
            base = re.sub(r'[^a-z0-9]+', '-', f'{page}-{key}'.lower()).strip('-')
            if url.startswith('http'):
                tag = hashlib.sha1(url.encode('utf-8')).hexdigest()[:8]
                lines[0] = grab_image(url, f'{base}-{tag}', 'cms', max_width=IMAGE_WIDTHS.get((page, key), HERO_WIDTH))
                values[key] = '\n'.join(lines)
            keep = os.path.basename(lines[0]) if lines[0] else None
            for name in os.listdir(IMG_DIR):
                if name.startswith(f'cms-{base}-') and name != keep:
                    os.remove(os.path.join(IMG_DIR, name))
                    print(f'  removed replaced image {name}')


def pull_articles():
    """Knowledge articles and their categories -> data/articles.json (see
    tools/build-articles.py).

    Before plugin 1.8.0 neither route exists; the articles already in the
    repository are kept. Once they exist, WordPress is the source: an article
    deleted or unpublished there disappears from the site.
    """
    terms = api('article_topics', optional=True, per_page=100)
    posts = api('articles', optional=True, per_page=100, status='publish', _embed='wp:featuredmedia')
    if terms is None or posts is None:
        print('articles: not available yet (plugin 1.8.0 or later needed) — '
              'the articles in data/articles.json are kept')
        _used_sources.update({k: v for k, v in _seen_sources.items() if k.startswith('assets/img/article-')})
        return

    topics, by_id = [], {}
    for t in terms:
        meta = t.get('meta') or {}
        slug = urllib.parse.unquote(t.get('slug') or '') or f'topic-{t["id"]}'
        by_id[t['id']] = slug
        topics.append({'slug': slug, 'name': clean(t.get('name')),
                       'color': meta.get('color') or 'sky', 'icon': meta.get('icon') or 'book-open',
                       'order': int(meta.get('order') or 0)})

    articles = []
    for p in posts:
        meta = p.get('meta') or {}
        title = clean((p.get('title') or {}).get('rendered'))
        slug = urllib.parse.unquote(p.get('slug') or '')
        # As with products: a Hebrew slug cannot be the address. Plugin 1.8.0
        # writes article-<id> itself; this agrees with it.
        if not re.fullmatch(r'[a-z0-9-]+', slug):
            slug = f'article-{p["id"]}'
        topic_ids = p.get('article_topics') or []
        media = ((p.get('_embedded') or {}).get('wp:featuredmedia') or [{}])[0]
        image = grab_image(media.get('source_url'), slug, 'article') if media.get('source_url') else ''
        articles.append({
            'id': p['id'], 'slug': slug, 'title': title,
            'topic': by_id.get(topic_ids[0], '') if topic_ids else '',
            'body': (p.get('content') or {}).get('rendered', ''),
            'image': image or '', 'image_alt': clean(media.get('alt_text')) or title,
            'seo_title': meta.get('seo_title', ''), 'description': meta.get('seo_description', ''),
            'card_title': meta.get('card_title', ''), 'card_text': meta.get('card_text', ''),
            'lead': meta.get('lead', ''), 'summary': meta.get('summary', ''), 'faq': meta.get('faq', ''),
            'cta_title': meta.get('cta_title', ''), 'cta_text': meta.get('cta_text', ''),
            'cta_button': meta.get('cta_button', ''), 'cta_link': meta.get('cta_link', ''),
            'published': p.get('date', ''), 'modified': p.get('modified', ''),
        })

    path = os.path.join(ROOT, 'data', 'articles.json')
    with open(path, 'w', encoding='utf-8', newline='\n') as f:
        json.dump({'topics': topics, 'articles': articles}, f, ensure_ascii=False, indent=2)
        f.write('\n')
    print(f'articles: {len(articles)} published, {len(topics)} categories -> data/articles.json')


if __name__ == '__main__':
    main()
