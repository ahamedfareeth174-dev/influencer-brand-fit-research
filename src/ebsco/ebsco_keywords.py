"""Enrich EBSCO_clean.csv with EBSCO's labeled Keywords field.

Uses existing EBSCO permalink URLs (plink) rather than guessing the search UI.
Keywords are marked for provenance review in a separate status CSV: the label
'Keywords' alone does NOT prove the terms were supplied by authors.

Usage:
 py ebsco_keywords_direct_v2.py EBSCO_clean.csv --limit 10 --headed
 py ebsco_keywords_direct_v2.py EBSCO_clean.csv --headed --limit 0
"""
import argparse
import csv
import os
import re
import time
from pathlib import Path
from urllib.parse import urlparse, urlunparse
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeout, Error as PlaywrightError

COLUMNS = ['Title','author','abstract','keywords','publication year','journal','volume','Issue','DOI','url']
PROXY_HOST = os.getenv('EBSCO_PROXY_HOST', 'research.ebsco.com')
LOGIN_URL = os.getenv('EBSCO_LOGIN_URL', 'https://research.ebsco.com/')

def doi_key(value):
    return re.sub(r'^https?://(?:dx\.)?doi\.org/', '', (value or '').strip(), flags=re.I).lower()

def proxied_link(url):
    """Rewrite only genuine research.ebsco.com links to UNCW's proxy hostname."""
    parsed = urlparse((url or '').strip())
    if parsed.scheme not in ('http', 'https'):
        return ''
    if parsed.hostname == 'research.ebsco.com':
        return urlunparse(parsed._replace(netloc=PROXY_HOST, scheme='https'))
    if parsed.hostname == PROXY_HOST:
        return url
    return ''

def extract_keywords(page):
    """Extract only text in a list item whose strong label is exactly Keywords."""
    return page.evaluate(r'''() => {
        for (const label of document.querySelectorAll('li strong')) {
            if (label.textContent.trim().toLowerCase() !== 'keywords') continue;
            const li = label.closest('li');
            if (!li) continue;
            const copy = li.cloneNode(true);
            for (const strong of copy.querySelectorAll('strong')) {
                if (strong.textContent.trim().toLowerCase() === 'keywords') strong.remove();
            }
            const result = (copy.textContent || '').replace(/\s+/g, ' ').trim();
            if (result) return result;
        }
        return '';
    }''')

def verify_record(page, doi, title):
    """Only accept a DOI if present in rendered record text or a DOI-bearing link."""
    body = page.locator('body').inner_text(timeout=12000).lower()
    if doi and doi in body:
        return True
    hrefs = page.locator('a[href*="doi.org/"]').evaluate_all('(els) => els.map(e => e.href.toLowerCase())')
    return bool(doi and any(doi in href for href in hrefs))

def atomic_save(path, rows):
    tmp = Path(str(path) + '.tmp')
    with tmp.open('w', newline='', encoding='utf-8-sig') as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    os.replace(tmp, path)

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('input', help='EBSCO_clean.csv')
    ap.add_argument('--output', default='EBSCO_permalinks_enriched.csv')
    ap.add_argument('--limit', type=int, default=10, help='Number of unprocessed records to attempt; 0 means all')
    ap.add_argument('--headed', action='store_true', help='Show browser (required for manual university login)')
    ap.add_argument('--delay', type=float, default=2.0)
    ap.add_argument('--retry-errors', action='store_true', help='Retry previously attempted records')
    args = ap.parse_args()
    src, out = Path(args.input), Path(args.output)
    if src.resolve() == out.resolve():
        ap.error('Input and output must differ')
    with src.open(newline='', encoding='utf-8-sig') as f:
        rows = [{c: r.get(c, '') for c in COLUMNS} for r in csv.DictReader(f)]
    if not rows:
        ap.error('Input has no records')
    status_path = out.with_suffix('.status.csv')
    statuses = {}
    if out.exists():
        with out.open(newline='', encoding='utf-8-sig') as f:
            previous = list(csv.DictReader(f))
        if len(previous) != len(rows) or any(doi_key(a['DOI']) != doi_key(b['DOI']) or a['Title'] != b['Title'] for a, b in zip(previous, rows)):
            ap.error('Existing output rows differ from input. Choose a new --output name.')
        for i, old in enumerate(previous):
            if old.get('keywords', '').strip():
                rows[i]['keywords'] = old['keywords']
    if status_path.exists():
        with status_path.open(newline='', encoding='utf-8-sig') as f:
            statuses = {int(r['row']): r['status'] for r in csv.DictReader(f)}

    def checkpoint():
        atomic_save(out, rows)
        tmp = Path(str(status_path) + '.tmp')
        with tmp.open('w', newline='', encoding='utf-8-sig') as f:
            w = csv.writer(f)
            w.writerow(['row', 'status'])
            w.writerows(sorted(statuses.items()))
        os.replace(tmp, status_path)

    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            user_data_dir=str(Path('.ebsco_uncw_profile').resolve()),
            headless=not args.headed,
            viewport={'width': 1360, 'height': 900},
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            page.goto(LOGIN_URL, wait_until='domcontentloaded', timeout=60000)
        except PlaywrightError as e:
            print('Initial navigation warning:', str(e)[:160])
        print('This version uses CSV EBSCO /plink/ URLs, NOT the EBSCO search box.')
        print('Log in through UNCW in the opened browser. Wait until EBSCO is visible.')
        input('Then press Enter here to begin... ')
        if any(x in page.url.lower() for x in ('login.liblink.', 'shibboleth', '/login', 'duosecurity')):
            print('Still on UNCW login. Finish login and rerun.')
            ctx.close()
            return
        attempted = 0
        try:
            for i, row in enumerate(rows, 1):
                if row['keywords'].strip():
                    continue
                if not args.retry_errors and i in statuses and statuses[i] in ('FOUND_REVIEW_AUTHOR_PROVENANCE', 'KEYWORDS_NOT_FOUND', 'DOI_NOT_VERIFIED_MANUAL_REVIEW', 'NO_EBSCO_PERMALINK'):
                    continue
                if args.limit and attempted >= args.limit:
                    break
                doi = doi_key(row['DOI'])
                link = proxied_link(row['url'])
                if not link:
                    statuses[i] = 'NO_EBSCO_PERMALINK'
                    print(f'[{i}/{len(rows)}] NO_EBSCO_PERMALINK | {doi}')
                    checkpoint()
                    continue
                attempted += 1
                try:
                    try:
                        page.goto(link, wait_until='domcontentloaded', timeout=60000)
                    except PlaywrightError as exc:
                        # Some EBSCO redirects interrupt navigation but still land on the record.
                        print('Navigation warning:', str(exc)[:100])
                    page.wait_for_timeout(1800)
                    if any(x in page.url.lower() for x in ('login.liblink.', 'shibboleth', '/login', 'duosecurity')):
                        status = 'LOGIN_REQUIRED'
                    elif not verify_record(page, doi, row['Title']):
                        status = 'DOI_NOT_VERIFIED_MANUAL_REVIEW'
                    else:
                        kw = extract_keywords(page)
                        if kw:
                            row['keywords'] = kw
                            status = 'FOUND_REVIEW_AUTHOR_PROVENANCE'
                        else:
                            status = 'KEYWORDS_NOT_FOUND'
                except (PlaywrightError, Exception) as exc:
                    status = 'ERROR_' + re.sub(r'[^A-Z0-9]+', '_', str(exc).upper())[:65]
                statuses[i] = status
                print(f'[{i}/{len(rows)}] {status} | {doi}')
                checkpoint()
                if status == 'LOGIN_REQUIRED':
                    print('Session expired. Log in again before resuming.')
                    break
                time.sleep(max(args.delay, 0))
        except KeyboardInterrupt:
            print('\nStopped by Ctrl+C; saved progress.')
        finally:
            checkpoint()
            ctx.close()
    print('Output:', out)
    print('Review log:', status_path)

if __name__ == '__main__':
    main()
