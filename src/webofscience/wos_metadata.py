"""Enrich a Web of Science CSV using a signed-in Playwright browser.

py wos_playwright.py WebOfScience.csv --headed --limit 10
py wos_playwright.py WebOfScience.csv --headed
py wos_playwright.py WebOfScience.csv --headed --retry-errors

Requires: pip install playwright && python -m playwright install chromium
Uses normal institutional authentication; does not bypass access restrictions.
"""
import argparse
import csv
import re
import time
from pathlib import Path
from urllib.parse import quote
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError

EXTRA = ['Abstract', 'Keywords', 'Keywords Plus', 'Volume', 'Issue', 'Extraction Source', 'Scrape Status', 'Scrape Error']
RETRYABLE = {'ERROR', 'TIMEOUT', 'HTTP_ERROR', 'LOGIN_REQUIRED', 'NOT_FOUND', 'PARTIAL', 'ACCESS_DENIED'}
LOGIN_HINTS = ('login.liblink.', 'login.microsoftonline.', 'shibboleth', 'duosecurity.com', '/login?', 'login.clarivate.com', 'access.clarivate.com')

def norm(value):
    return re.sub(r'\s+', ' ', value or '').strip()

def col(row, *names):
    mapping = {re.sub(r'[^a-z0-9]', '', k.lower()): k for k in row}
    for name in names:
        key = mapping.get(re.sub(r'[^a-z0-9]', '', name.lower()))
        if key and norm(row.get(key, '')):
            return norm(row[key])
    return ''

def article_url(row):
    value = col(row, 'URL', 'Article URL', 'Record URL', 'Link', 'Web of Science URL', 'Full Record URL', 'Permalink')
    if value.startswith(('https://', 'http://')):
        return value
    ut = col(row, 'UT', 'Accession Number', 'WOS ID', 'Web of Science ID')
    if ut:
        if not ut.upper().startswith('WOS:'):
            ut = 'WOS:' + ut
        return 'https://www.webofscience.com/wos/woscc/full-record/' + quote(ut, safe=':')
    doi = col(row, 'DOI', 'Item DOI')
    if doi:
        doi = re.sub(r'^https?://(?:dx\.)?doi\.org/', '', doi, flags=re.I)
        return 'https://doi.org/' + quote(doi, safe='/')
    return ''

def save(path, rows, fields):
    temp = path.with_suffix(path.suffix + '.tmp')
    with temp.open('w', newline='', encoding='cp1252') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)
    temp.replace(path)

def parse_fields(frame):
    return frame.evaluate(r'''() => {
      const clean = x => (x || '').replace(/\s+/g, ' ').trim();
      const result = {abstract:'', keywords:'', plus:'', volume:'', issue:'', source:''};
      const meta = [...document.querySelectorAll('meta')];
      const getMeta = (...names) => {
        for (const name of names) {
          const hit = meta.find(m => (m.getAttribute('name') || m.getAttribute('property') || '').toLowerCase() === name);
          if (hit && clean(hit.content)) return clean(hit.content);
        }
        return '';
      };
      result.abstract = getMeta('citation_abstract', 'dc.description.abstract');
      result.keywords = getMeta('citation_keywords', 'citation_keyword');
      result.volume = getMeta('citation_volume');
      result.issue = getMeta('citation_issue');
      if (Object.values(result).some(Boolean)) result.source = 'citation metadata';
      const patterns = {
        abstract: /^abstract\s*:?$/i,
        keywords: /^(author keywords|author-supplied keywords|author supplied keywords)\s*:?$/i,
        plus: /^keywords plus(?:®|\u00ae)?\s*:?$/i,
        volume: /^(volume|vol\.)\s*:?$/i,
        issue: /^(issue|number)\s*:?$/i
      };
      const valid = (key, value) => {
        if (!value || value.length > (key === 'abstract' ? 12000 : 2000)) return false;
        if (key === 'abstract') return value.length >= 35;
        if (key === 'volume' || key === 'issue') return /^[A-Za-z0-9][A-Za-z0-9 .\-\/()]{0,35}$/.test(value);
        return true;
      };
      const nodes = document.querySelectorAll('dt, th, strong, b, h2, h3, h4, [class*="label"], [data-testid*="label"], [data-test*="label"]');
      for (const node of nodes) {
        const label = clean(node.innerText || node.textContent);
        const key = Object.keys(patterns).find(k => patterns[k].test(label));
        if (!key || result[key]) continue;
        let value = '';
        if (node.tagName === 'DT' && node.nextElementSibling?.tagName === 'DD') value = clean(node.nextElementSibling.innerText);
        if (!value && node.tagName === 'TH' && node.nextElementSibling?.tagName === 'TD') value = clean(node.nextElementSibling.innerText);
        if (!value && node.nextElementSibling) value = clean(node.nextElementSibling.innerText);
        if (!value && node.parentElement) {
          const parent = clean(node.parentElement.innerText);
          if (parent.toLowerCase().startsWith(label.toLowerCase())) value = clean(parent.slice(label.length).replace(/^\s*:\s*/, ''));
        }
        if (valid(key, value) && value.toLowerCase() !== label.toLowerCase()) {
          result[key] = value;
          result.source = result.source || 'Web of Science labeled fields';
        }
      }
      // Support inline fields, but avoid extracting entire page sections as values.
      for (const node of document.querySelectorAll('p, li, div, span')) {
        if (node.children.length > 3) continue;
        const t = clean(node.innerText);
        if (!t || t.length > 1200) continue;
        for (const [key, pattern] of [
          ['keywords', /^Author Keywords\s*:\s*(.+)$/i],
          ['plus', /^Keywords Plus(?:®)?\s*:\s*(.+)$/i],
          ['volume', /^Volume\s*:\s*(.+)$/i],
          ['issue', /^Issue\s*:\s*(.+)$/i]
        ]) {
          if (result[key]) continue;
          const m = t.match(pattern);
          if (m && valid(key, m[1])) {result[key] = m[1]; result.source = result.source || 'Web of Science visible fields';}
        }
      }
      return result;
    }''')

def extract(page):
    records = []
    for frame in page.frames:
        try:
            records.append(parse_fields(frame))
        except Exception:
            pass
    return {key: next((norm(r[key]) for r in records if r.get(key)), '')
            for key in ('abstract', 'keywords', 'plus', 'volume', 'issue', 'source')}

def login_page(page):
    return any(hint in page.url.lower() for hint in LOGIN_HINTS)

def main():
    parser = argparse.ArgumentParser(description='Web of Science Playwright metadata extractor')
    parser.add_argument('input', help='Web of Science CSV export')
    parser.add_argument('--output', default='WOS_playwright_enriched.csv')
    parser.add_argument('--profile', default='.wos_browser_profile')
    parser.add_argument('--headed', action='store_true')
    parser.add_argument('--limit', type=int, default=0, help='Maximum records to attempt this run')
    parser.add_argument('--delay', type=float, default=2.0)
    parser.add_argument('--retry-errors', action='store_true')
    args = parser.parse_args()
    source, target = Path(args.input), Path(args.output)
    if source.resolve() == target.resolve(): parser.error('Input and output must be different')
    with source.open(newline='', encoding='cp1252') as stream:
        reader = csv.DictReader(stream)
        fields, rows = list(reader.fieldnames or []), list(reader)
    if not rows: parser.error('Input CSV is empty')
    if not any(article_url(row) for row in rows):
        parser.error('Need a URL, DOI, or Web of Science accession number (UT) column')
    fields += [field for field in EXTRA if field not in fields]
    if target.exists():
        with target.open(newline='', encoding='cp1252') as stream:
            old = list(csv.DictReader(stream))
        if len(old) != len(rows) or any(article_url(a) != article_url(b) for a, b in zip(old, rows)):
            parser.error('Existing output differs from input; choose a new --output file')
        rows = old
        print(f'Resuming {len(rows)} records', flush=True)
    attempted = 0
    with sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(str(Path(args.profile).resolve()),
            headless=not args.headed, viewport={'width': 1280, 'height': 900}, locale='en-US')
        page = context.pages[0] if context.pages else context.new_page()
        if args.headed:
            print('Sign in to Web of Science through UNCW if needed. Press Enter when ready.', flush=True)
            input()
        try:
            for index, row in enumerate(rows, 1):
                status = row.get('Scrape Status', '')
                if status and (not args.retry_errors or status not in RETRYABLE): continue
                if args.limit and attempted >= args.limit: break
                url = article_url(row)
                if not url:
                    row.update({'Scrape Status':'NO_URL', 'Scrape Error':'Missing URL, UT, or DOI'})
                else:
                    try:
                        response = page.goto(url, wait_until='domcontentloaded', timeout=45000)
                        page.wait_for_timeout(2500)
                        if login_page(page):
                            if args.headed:
                                print('Authentication needed. Finish sign-in in browser, then press Enter.', flush=True)
                                input()
                                if login_page(page):
                                    page.goto(url, wait_until='domcontentloaded', timeout=45000)
                                    page.wait_for_timeout(2000)
                            if login_page(page):
                                row.update({'Scrape Status':'LOGIN_REQUIRED', 'Scrape Error':page.url[:180]})
                                save(target, rows, fields)
                                print('Login still required; stopping.', flush=True)
                                break
                        if response and response.status >= 400 and page.url == url:
                            row.update({'Scrape Status':'HTTP_ERROR', 'Scrape Error':f'HTTP {response.status}'})
                        else:
                            data = extract(page)
                            for field, key in [('Abstract','abstract'), ('Keywords','keywords'),
                                               ('Keywords Plus','plus'), ('Volume','volume'), ('Issue','issue')]:
                                if data[key] and not norm(row.get(field, '')):
                                    row[field] = data[key]
                            row['Extraction Source'] = data['source']
                            row['Scrape Status'] = ('COMPLETE' if row.get('Abstract') and row.get('Keywords') else
                                'PARTIAL' if any(row.get(k) for k in ('Abstract','Keywords','Keywords Plus','Volume','Issue')) else 'NOT_FOUND')
                            row['Scrape Error'] = ''
                    except PlaywrightTimeoutError as exc:
                        row.update({'Scrape Status':'TIMEOUT', 'Scrape Error':str(exc)[:180]})
                    except Exception as exc:
                        row.update({'Scrape Status':'ERROR', 'Scrape Error':str(exc)[:180]})
                attempted += 1
                print(f'[{index}/{len(rows)}] {row.get("Scrape Status")} | abstract={len(row.get("Abstract", ""))} | keywords={len(row.get("Keywords", ""))} | volume={row.get("Volume", "")} | issue={row.get("Issue", "")}', flush=True)
                if attempted % 10 == 0: save(target, rows, fields)
                time.sleep(max(0, args.delay))
        finally:
            save(target, rows, fields)
            context.close()
    print(f'Saved {target} | attempted this run: {attempted}')

if __name__ == '__main__':
    main()
