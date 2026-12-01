#!/usr/bin/env python3
"""Enrich a Web of Science CSV with article URLs and author-supplied keywords.

Usage:
  pip install requests beautifulsoup4 playwright
  python -m playwright install chromium
  python wos_extract.py input.csv --output enriched.csv
  python wos_extract.py input.csv --browser --headed --limit 10

Browser mode uses an existing signed-in Web of Science browser session or allows
manual sign-in. It does not bypass authentication or access controls.
"""
import argparse
import csv
import html
import re
import time
from pathlib import Path
from urllib.parse import quote, urlparse

import requests

DOI_RE = re.compile(r'10\.\d{4,9}/[^\s<>"\']+', re.I)
HEADERS = {'User-Agent': 'ResearchMetadataEnricher/1.0 (academic bibliographic metadata lookup)'}


def pick(row, names):
    normalized = {re.sub(r'[^a-z0-9]', '', k.lower()): k for k in row}
    for name in names:
        key = normalized.get(re.sub(r'[^a-z0-9]', '', name.lower()))
        if key and (row.get(key) or '').strip():
            return row[key].strip()
    return ''


def doi_clean(value):
    value = value.strip()
    match = DOI_RE.search(value)
    return match.group(0).rstrip('.,;)]}') if match else ''


def clean_keywords(value):
    if not value:
        return ''
    parts = [re.sub(r'\s+', ' ', p).strip(' ;,') for p in re.split(r';|\s*\|\s*', html.unescape(value))]
    return '; '.join(dict.fromkeys(p for p in parts if p))


def get_json(session, url):
    try:
        response = session.get(url, timeout=20)
        if response.status_code == 200:
            return response.json()
    except (requests.RequestException, ValueError):
        pass
    return {}


def crossref(session, doi):
    if not doi:
        return ''
    data = get_json(session, 'https://api.crossref.org/works/' + quote(doi, safe=''))
    msg = data.get('message') or {}
    # Crossref's resource URL is a publisher DOI destination, not a WoS link.
    return msg.get('URL') or ''


def openalex(session, doi):
    if not doi:
        return '', ''
    data = get_json(session, 'https://api.openalex.org/works/https://doi.org/' + quote(doi, safe='/'))
    location = data.get('best_oa_location') or data.get('primary_location') or {}
    url = location.get('landing_page_url') or location.get('pdf_url') or ''
    # OpenAlex concepts/topics are NOT author keywords. Do not use them.
    return url, ''


def keyword_from_page(page):
    """Conservative DOM extraction: only explicitly labeled author keywords."""
    return page.evaluate('''() => {
      const norm = s => (s || '').replace(/\\s+/g, ' ').trim();
      const nodes = [...document.querySelectorAll('h1,h2,h3,h4,h5,dt,div,span,strong,b,p')];
      for (const node of nodes) {
        const own = norm(node.textContent);
        if (!/^(author keywords?|author-supplied keywords?)\\s*:?$/i.test(own)) continue;
        const next = node.nextElementSibling || node.parentElement?.nextElementSibling;
        if (!next) continue;
        const raw = norm(next.innerText || next.textContent);
        if (raw && raw.length < 1500 && !/^(keywords? plus|abstract)$/i.test(raw)) return raw;
      }
      return '';
    }''')


def browser_lookup(context, url, wait_ms):
    if not url or 'webofscience.com' not in urlparse(url).netloc.lower():
        return '', 'NO_WOS_URL'
    page = context.new_page()
    try:
        page.goto(url, wait_until='domcontentloaded', timeout=45000)
        page.wait_for_timeout(wait_ms)
        if any(s in page.url.lower() for s in ('login', 'signin', 'shibboleth', 'sso')):
            return '', 'LOGIN_REQUIRED'
        result = clean_keywords(keyword_from_page(page))
        return (result, 'FOUND_WOS') if result else ('', 'REVIEW_WOS_KEYWORDS_NOT_FOUND')
    except Exception as exc:
        return '', 'BROWSER_ERROR_' + type(exc).__name__
    finally:
        page.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('input', help='Web of Science CSV input')
    parser.add_argument('--output', default='wos_enriched.csv')
    parser.add_argument('--limit', type=int, default=0)
    parser.add_argument('--browser', action='store_true', help='Visit existing Web of Science article URLs')
    parser.add_argument('--headed', action='store_true', help='Show browser window')
    parser.add_argument('--profile', default='wos_browser_profile', help='Persistent Playwright browser profile')
    parser.add_argument('--wait-ms', type=int, default=2500)
    parser.add_argument('--delay', type=float, default=0.5)
    args = parser.parse_args()

    input_path = Path(args.input)
    if input_path.resolve() == Path(args.output).resolve():
        parser.error("Input and output must differ")
    with input_path.open('rb') as raw:
        data = raw.read()
    try:
        decoded = data.decode('utf-8-sig')
    except UnicodeDecodeError:
        decoded = data.decode('cp1252')
    import io
    with io.StringIO(decoded, newline='') as f:
        sample = f.read(4096)
        f.seek(0)
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=',;\t')
        except csv.Error:
            dialect = csv.excel
        reader = csv.DictReader(f, dialect=dialect)
        columns = reader.fieldnames or []
        rows = list(reader)
    if args.limit:
        rows = rows[:args.limit]

    extra = ['Extracted DOI', 'Article URL', 'Web of Science URL', 'Author Keywords', 'Keywords Source', 'Extraction Status']
    fields = list(dict.fromkeys(columns + extra))
    session = requests.Session()
    session.headers.update(HEADERS)

    browser = None
    context = None
    if args.browser:
        from playwright.sync_api import sync_playwright
        browser = sync_playwright().start()
        context = browser.chromium.launch_persistent_context(args.profile, headless=not args.headed)
        if args.headed:
            page = context.new_page()
            page.goto('https://www.webofscience.com/', wait_until='domcontentloaded')
            input('Sign in manually if necessary, then press Enter here to continue... ')
            page.close()

    try:
        with open(args.output, 'w', encoding='utf-8-sig', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=fields)
            writer.writeheader()
            for index, row in enumerate(rows, 1):
                doi = doi_clean(pick(row, ['DOI', 'DI', 'Digital Object Identifier', 'DOI Link']))
                raw_url = pick(row, ['Web of Science URL', 'WoS URL', 'Record URL', 'URL', 'Article URL', 'Link', 'UT'])
                wos_url = raw_url if 'webofscience.com' in urlparse(raw_url).netloc.lower() else ''
                author_kw = clean_keywords(pick(row, ['Author Keywords', 'Author-Supplied Keywords', 'DE']))
                # Do not treat generic Keywords or ID (Keywords Plus) as author keywords.
                kw_source = 'CSV' if author_kw else ''
                status = 'CSV_KEYWORDS' if author_kw else 'MISSING_AUTHOR_KEYWORDS'
                article_url = raw_url if raw_url.startswith(('https://', 'http://')) and not wos_url else ''
                if doi and not article_url:
                    article_url = crossref(session, doi)
                    if not article_url:
                        article_url, _ = openalex(session, doi)
                if not article_url and doi:
                    article_url = 'https://doi.org/' + doi
                if args.browser and not author_kw:
                    author_kw, status = browser_lookup(context, wos_url, args.wait_ms)
                    if author_kw:
                        kw_source = 'Web of Science page'
                row.update({'Extracted DOI': doi, 'Article URL': article_url,
                            'Web of Science URL': wos_url, 'Author Keywords': author_kw,
                            'Keywords Source': kw_source, 'Extraction Status': status})
                writer.writerow(row)
                f.flush()
                print(f'[{index}/{len(rows)}] {status} | {doi or pick(row, ["Title", "Article Title", "TI"])[:65]}', flush=True)
                if args.delay:
                    time.sleep(args.delay)
    finally:
        if context:
            context.close()
        if browser:
            browser.stop()
    print('Saved:', args.output)


if __name__ == '__main__':
    main()
