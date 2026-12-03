"""Check the built public manual's local links/assets and current app version.

Run after the strict MkDocs build: python3 scripts/docs_site_check.py
"""
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit, unquote
import re
import tomllib
from rawtims.branding import APP_NAME

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / 'build/site'


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = set()
        self.links = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get('id'):
            self.ids.add(attrs['id'])
        self.links.extend(attrs[k] for k in ('src', 'href') if attrs.get(k))
        for entry in attrs.get('srcset', '').split(','):
            if entry.strip():
                self.links.append(entry.strip().split()[0])


def main():
    version = tomllib.loads((ROOT / 'pyproject.toml').read_text())['project']['version']
    for path in (ROOT / 'README.md', ROOT / 'docs/site/index.md'):
        if version not in path.read_text():
            raise SystemExit(f'{path.name}: update documentation for app version {version}')
    pages = {}
    for path in SITE.rglob('*.html'):
        parser = Page()
        parser.feed(path.read_text())
        pages[path.resolve()] = parser
    if not pages:
        raise SystemExit('Run the strict MkDocs build first.')
    count = 0
    errors = []
    for path, page in pages.items():
        for link in page.links:
            url = urlsplit(link)
            if url.scheme or url.netloc:
                continue
            count += 1
            raw = unquote(url.path)
            # Material's 404 page uses site-root URLs because its request depth is unknown.
            site_prefix = f'/{APP_NAME}/'
            if raw.startswith(site_prefix):
                target = (SITE / raw[len(site_prefix):]).resolve()
            else:
                target = (path.parent / raw).resolve() if raw else path
            if target.is_dir():
                target /= 'index.html'
            if not target.is_relative_to(SITE.resolve()) or not target.exists():
                errors.append(f'{path.name}: missing or escaping link {link}')
            elif url.fragment and target in pages and unquote(url.fragment) not in pages[target].ids:
                errors.append(f'{path.name}: missing anchor {link}')
    for path in SITE.rglob('*.css'):
        for link in re.findall(r'url\([\'\"]?([^\)\'\"]+)', path.read_text()):
            if not urlsplit(link).scheme and not (path.parent / unquote(link.split('#')[0])).exists():
                errors.append(f'{path.name}: missing CSS asset {link}')
    if errors:
        raise SystemExit('\n'.join(errors))
    print(f'Validated {len(pages)} HTML pages, {count} local links and CSS assets; app {version}.')


if __name__ == '__main__':
    main()
