"""Extract EBSCO record metadata from /plink/ URLs using an authenticated browser.
Install: py -m pip install playwright
         py -m playwright install chromium
Run:     py ebsco_extract.py list.txt --headed --limit 10
         py ebsco_extract.py list.txt --headed
Browser login is interactive; no passwords are stored by this script.
"""
import argparse
import csv
import re
import time
from pathlib import Path
from urllib.parse import urlparse
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeout

FIELDS = ['url','title','doi','volume','issue','abstract','keywords','status','note']
DOI = re.compile(r'\b10\.\d{4,9}/[^\s<>";,]+', re.I)
LOGIN = re.compile(r'login\.liblink\.uncw\.edu|/login|/signin|/saml|duosecurity|shibboleth', re.I)
LABELS = {
 'volume': ['Volume'],
 'issue': ['Issue'],
 'abstract': ['Abstract'],
 'keywords': ['Author-Supplied Keywords', 'Keywords', 'Author Keywords'],
 'doi': ['DOI','Digital Object Identifier'],
}
STOP = re.compile(r'^(?:Abstract|Author[- ]Supplied Keywords|Author Keywords|Keywords|Subject Terms|DOI|Digital Object Identifier|Volume|Issue|Pages|Page Start|Page End|ISSN|ISBN|Publication Date|Source|Journal|Publisher|Authors?|Accession Number|Database|Full Text|References|Cited By|Language|Document Type|Publication Type|Subjects?|Affiliations?|Copyright|Description|Notes?|Related Information|Tools|Share|Cite|Export|Save|Print|Permalink|Record Details|Detailed Record)$',re.I)

def clean(s):
    return re.sub(r'\s+', ' ', s or '').strip()

def extract_labeled(lines, names, multiline=False):
    for i, line in enumerate(lines):
        for name in names:
            m = re.match(r'^'+re.escape(name)+r'\s*[:：]\s*(.*)$',line,re.I)
            if m and m.group(1).strip():
                return clean(m.group(1))
            if re.fullmatch(re.escape(name)+r'\s*:?\s*',line,re.I):
                values=[]
                for nxt in lines[i+1:i+(35 if multiline else 4)]:
                    if STOP.fullmatch(nxt): break
                    if not multiline and len(values)>=1: break
                    values.append(nxt)
                if values: return clean(' '.join(values))
    return ''

def get_data(page):
    # Use visible text only. Avoid guessing fields from arbitrary article body text.
    text=page.locator('body').inner_text(timeout=12000)
    lines=[clean(x) for x in text.splitlines() if clean(x)]
    record={k:'' for k in FIELDS}
    record['title']=clean(page.title())
    record['doi']=extract_labeled(lines,LABELS['doi'])
    if not record['doi']:
        # DOI only when explicitly labeled or present in citation metadata
        try:
            record['doi']=page.locator('meta[name="citation_doi"]').first.get_attribute('content',timeout=500) or ''
        except Exception: pass
    if record['doi']:
        match=DOI.search(record['doi'])
        record['doi']=match.group(0).rstrip('.)') if match else ''
    record['volume']=extract_labeled(lines,LABELS['volume'])
    record['issue']=extract_labeled(lines,LABELS['issue'])
    record['abstract']=extract_labeled(lines,LABELS['abstract'],True)
    # Prefer author-supplied keywords; fall back to the generic Keywords field.
    # Do not use Subject Terms as a substitute for author keywords.
    record['keywords']=extract_labeled(lines, ['Author-Supplied Keywords'], True)
    if not record['keywords']:
        record['keywords']=extract_labeled(lines, ['Keywords', 'Author Keywords'], True)
    # Citation metadata sometimes supplies volume and issue in separate meta tags.
    for key, tag in [('volume','citation_volume'),('issue','citation_issue'),('title','citation_title')]:
        if not record[key]:
            try: record[key]=clean(page.locator(f'meta[name="{tag}"]').first.get_attribute('content',timeout=500))
            except Exception: pass
    # Reject suspicious values from unrelated page UI.
    for key in ('volume','issue'):
        if record[key] and (len(record[key])>35 or not re.match(r'^[\w\d]',record[key])): record[key]=''
    return record

def save(path, rows):
    tmp=path.with_suffix('.tmp')
    with tmp.open('w',newline='',encoding='utf-8-sig') as f:
        w=csv.DictWriter(f,fieldnames=FIELDS); w.writeheader(); w.writerows(rows)
    tmp.replace(path)

def main():
    p=argparse.ArgumentParser()
    p.add_argument('input',type=Path)
    p.add_argument('--output',type=Path,default=Path('ebsco_metadata.csv'))
    p.add_argument('--profile',type=Path,default=Path('ebsco_browser_profile'))
    p.add_argument('--limit',type=int,default=0)
    p.add_argument('--headed',action='store_true',help='Show browser (recommended for university login)')
    p.add_argument('--retry-failed',action='store_true')
    p.add_argument('--refresh',action='store_true',help='Revisit all URLs, including previously completed records')
    p.add_argument('--delay',type=float,default=2.0)
    args=p.parse_args()
    urls=list(dict.fromkeys(x.strip() for x in args.input.read_text(encoding='utf-8-sig').splitlines() if x.strip().startswith('https://research.ebsco.com/plink/')))
    if args.limit: urls=urls[:args.limit]
    existing={}
    if args.output.exists():
        with args.output.open(encoding='utf-8-sig',newline='') as f:
            existing={r['url']:r for r in csv.DictReader(f) if r.get('url')}
    with sync_playwright() as pw:
        context=pw.chromium.launch_persistent_context(str(args.profile.resolve()),headless=not args.headed,viewport={'width':1400,'height':900},accept_downloads=False)
        page=context.pages[0] if context.pages else context.new_page()
        print('Opening EBSCO. Complete UNCW/Duo login in this browser if prompted.')
        page.goto(urls[0] if urls else 'https://research.ebsco.com/',wait_until='domcontentloaded',timeout=60000)
        input('Once you can SEE an EBSCO article record (not the login page), press Enter here... ')
        if LOGIN.search(page.url):
            print('Still at a login page. Authentication must finish in this Playwright browser.'); context.close(); return
        for i,url in enumerate(urls,1):
            if url in existing and not args.refresh and (existing[url].get('status')=='OK' or not args.retry_failed):
                print(f'[{i}/{len(urls)}] SKIP previously processed'); continue
            row={k:'' for k in FIELDS};row['url']=url
            try:
                page.goto(url,wait_until='domcontentloaded',timeout=60000)
                page.wait_for_timeout(2200)
                if LOGIN.search(page.url):
                    row['status']='AUTH_REQUIRED';row['note']='Session expired or redirected to university login'
                    print('Authentication required again; stopping to avoid false results.')
                    existing[url]=row;save(args.output,[existing[u] for u in urls if u in existing]);break
                # EBSCO SPA records may render after DOM load.
                try: page.get_by_text('Abstract',exact=True).first.wait_for(timeout=5000)
                except PlaywrightTimeout: pass
                data=get_data(page);row.update(data)
                body=page.locator('body').inner_text(timeout=12000)
                if len(body.strip())<120 or re.search(r'access denied|page not found|something went wrong|unable to load',body[:1000],re.I):
                    row['status']='REVIEW';row['note']='Record not visibly loaded or access issue'
                elif not any(row[k] for k in ('doi','volume','issue','abstract','keywords')):
                    row['status']='REVIEW';row['note']='No labeled metadata detected; inspect page and adjust selectors'
                else:
                    row['status']='OK'
                print(f'[{i}/{len(urls)}] {row["status"]} vol={row["volume"][:12]!r} issue={row["issue"][:12]!r} abstract={bool(row["abstract"])} keywords={bool(row["keywords"])}')
            except Exception as exc:
                row['status']='ERROR';row['note']=str(exc)[:220]
                print(f'[{i}/{len(urls)}] ERROR: {row["note"]}')
            existing[url]=row
            save(args.output,[existing[u] for u in urls if u in existing])
            time.sleep(max(0,args.delay))
        context.close()
    print('Saved:',args.output.resolve())

if __name__=='__main__':main()
