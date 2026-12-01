"""Extract EBSCO record metadata from /plink/ URLs using an authenticated browser.
Install: py -m pip install playwright pymupdf
         py -m playwright install chromium
Run:     py ebsco_extract.py list.txt --headed --limit 10
         py ebsco_extract.py list.txt --headed
Browser login is interactive; no passwords are stored by this script.
"""
import argparse
import csv
import re
import time
import hashlib
import fitz
from pathlib import Path
from urllib.parse import urlparse
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeout

FIELDS = ['url','title','doi','volume','issue','abstract','keywords','keyword_source','pdf_path','status','note']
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

def pdf_keywords(pdf_path, debug=False):
    """Find explicit keyword fields despite PDF column/layout/line-break quirks."""
    with fitz.open(pdf_path) as doc:
        pages = [doc[i].get_text('text', sort=sort) for i in range(min(6, len(doc))) for sort in (True, False)]
    labels = re.compile(r'(?i)(?<![\w])(?:author[\s\-–—]*supplied[\s\-–—]*key[\s\-]*words?|author[\s\-]*key[\s\-]*words?|key[\s\-]*words?|index[\s\-]*terms)(?![\w])')
    end = re.compile(r'(?im)\b(?:abstract|introduction|background|jel\s+classification|article\s+history|received|accepted|published|corresponding\s+author|copyright|doi|1\s*[.\-]\s*introduction)\b')
    for raw in pages:
        # PDF line breaks, nonbreaking spaces and split words vary by publisher.
        text = raw.replace('\u00ad', '').replace('\u00a0', ' ').replace('\r', '\n')
        text = re.sub(r'(?i)key\s*\n\s*words', 'Keywords', text)
        text = re.sub(r'(?i)author\s*[-–—]?\s*\n\s*(?:supplied\s*)?keywords', 'Author Keywords', text)
        for match in labels.finditer(text):
            # Avoid prose mentions of keywords; prefer label at line start or after punctuation.
            line_start = text.rfind('\n', 0, match.start()) + 1
            prefix = text[line_start:match.start()].strip()
            if len(prefix) > 12 and not re.fullmatch(r'(?i)(?:article\s+info|metadata|\d+[.)]?)', prefix):
                continue
            tail = text[match.end():match.end()+700]
            tail = re.sub(r'^\s*[:：.\-–—|]\s*', '', tail)
            # Trim before the next section or explicit metadata label.
            stop = end.search(tail)
            if stop: tail = tail[:stop.start()]
            # Most keyword blocks span 1-4 lines; stop at blank line or heading.
            tail = re.split(r'\n\s*\n', tail, maxsplit=1)[0]
            lines = [x.strip() for x in tail.splitlines() if x.strip()]
            if not lines: continue
            value = clean(' '.join(lines[:4])).strip(' ,;:.–—-')
            if 3 <= len(value) <= 450 and not re.search(r'(?i)^(?:are|were|can|may|used|in\s+this\s+paper)\b', value):
                return value
    if debug:
        debug_path = Path(str(pdf_path) + '.extracted.txt')
        debug_path.write_text('\n\n--- PAGE/LAYOUT ---\n\n'.join(pages), encoding='utf-8')
        print('  Keyword not found. Extracted PDF text saved:', debug_path)
        if sum(len(x.strip()) for x in pages) < 100:
            print('  PDF has almost no extractable text (may be scanned or image-based).')
    return ''


def download_article_pdf(page, folder, url):
    """Use the EBSCO PDF Full Text control; never guess a PDF URL."""
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / (hashlib.sha256(url.encode()).hexdigest()[:20] + '.pdf')
    if dest.exists() and dest.stat().st_size > 1000:
        try:
            with fitz.open(dest) as doc:
                if len(doc): return dest, 'cached'
        except Exception: dest.unlink(missing_ok=True)

    controls = [
        page.get_by_role('link', name=re.compile(r'PDF Full Text|Download PDF|View PDF|Full Text PDF', re.I)),
        page.get_by_role('button', name=re.compile(r'PDF Full Text|Download PDF|View PDF|Full Text PDF', re.I)),
        page.locator('a[href*="pdf" i]'),
    ]
    for group in controls:
        try:
            control = group.first
            if not control.is_visible(timeout=1500): continue
            # The site may open a new tab, trigger a download, or display PDF inline.
            with page.context.expect_event('page', timeout=5000) as new_tab_info:
                control.click(timeout=6000)
            pdf_page = new_tab_info.value
        except Exception:
            pdf_page = None
            try:
                with page.expect_download(timeout=7000) as download_info:
                    control.click(timeout=5000)
                download_info.value.save_as(dest)
                with fitz.open(dest) as doc:
                    if len(doc): return dest, 'download'
            except Exception:
                pass
        candidates = [pdf_page, page] if pdf_page else [page]
        for candidate in candidates:
            if candidate is None: continue
            try:
                candidate.wait_for_load_state('domcontentloaded', timeout=8000)
            except Exception: pass
            try:
                current_url = candidate.url
                if current_url.startswith('https://') and ('pdf' in current_url.lower() or current_url.lower().endswith('.pdf')):
                    response = page.context.request.get(current_url, timeout=30000)
                    if response.ok and response.body()[:4] == b'%PDF':
                        dest.write_bytes(response.body())
                        with fitz.open(dest) as doc:
                            if len(doc): return dest, 'browser_pdf'
            except Exception: pass
        if pdf_page:
            try: pdf_page.close()
            except Exception: pass
    return None, 'no accessible PDF Full Text download found'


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
    p.add_argument('--pdf-dir',type=Path,default=Path('ebsco_pdfs'))
    p.add_argument('--debug-keywords',action='store_true',help='Save PDF text to .extracted.txt when keywords cannot be found')
    p.add_argument('--pdf-keywords-only',action='store_true',help='Only use keywords extracted from PDFs')
    args=p.parse_args()
    urls=list(dict.fromkeys(x.strip() for x in args.input.read_text(encoding='utf-8-sig').splitlines() if x.strip().startswith('https://research.ebsco.com/plink/')))
    if args.limit: urls=urls[:args.limit]
    existing={}
    if args.output.exists():
        with args.output.open(encoding='utf-8-sig',newline='') as f:
            existing={r['url']:{k:r.get(k,'') for k in FIELDS} for r in csv.DictReader(f) if r.get('url')}
    with sync_playwright() as pw:
        context=pw.chromium.launch_persistent_context(str(args.profile.resolve()),headless=not args.headed,viewport={'width':1400,'height':900},accept_downloads=True)
        page=context.pages[0] if context.pages else context.new_page()
        print('Opening EBSCO. Complete UNCW/Duo login in this browser if prompted.')
        page.goto(urls[0] if urls else 'https://research.ebsco.com/',wait_until='domcontentloaded',timeout=60000)
        input('Once you can SEE an EBSCO article record (not the login page), press Enter here... ')
        if LOGIN.search(page.url):
            print('Still at a login page. Authentication must finish in this Playwright browser.'); context.close(); return
        for i,url in enumerate(urls,1):
            if url in existing and not args.refresh and existing[url].get('pdf_path') and (existing[url].get('status')=='OK' or not args.retry_failed):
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
                pdf_path, pdf_status = download_article_pdf(page, args.pdf_dir, url)
                if pdf_path:
                    row['pdf_path'] = str(pdf_path)
                    pdf_kw = pdf_keywords(pdf_path, debug=args.debug_keywords)
                    if pdf_kw:
                        row['keywords'] = pdf_kw
                        row['keyword_source'] = 'PDF'
                    elif args.pdf_keywords_only:
                        row['keywords'] = ''
                else:
                    if args.pdf_keywords_only: row['keywords'] = ''
                    row['note'] = 'PDF: ' + pdf_status
                if row['keywords'] and not row['keyword_source']:
                    row['keyword_source'] = 'EBSCO record' 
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
