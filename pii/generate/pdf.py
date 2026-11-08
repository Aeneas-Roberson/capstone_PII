"""PDF copies of the records.

pdf/       printed from the HTML by headless Chromium (Playwright); has a text layer
pdf_scan/  every page rasterized at 200 dpi, thresholded to 1-bit black and white and saved as a
           single image, like an office scanner. No text layer, so a detector has to OCR it.

200 dpi 1-bit is the most detail that keeps the largest record under Google's 0.5 MB request limit
once it is base64-encoded. No noise, skew or blur is added.

    python -m pii.generate.pdf output/records/clean/labs
"""
import io
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

DPI = 200
THRESHOLD = 160
REQUEST_LIMIT = 512 * 1024 * 3 // 4  # bytes that fit in a 0.5 MB request after base64


def print_pdfs(folder):
    from playwright.sync_api import sync_playwright

    out = folder / 'pdf'
    out.mkdir(exist_ok=True)
    pages = sorted((folder / 'html').glob('*.html'))
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        tab = browser.new_page()
        for page in pages:
            tab.goto(page.resolve().as_uri())
            tab.pdf(path=str(out / f'{page.stem}.pdf'), format='Letter', print_background=True,
                    prefer_css_page_size=True)
        browser.close()
    return len(pages)


def scan(job):
    import pymupdf
    from PIL import Image

    source, target = job
    original = pymupdf.open(source)
    scanned = pymupdf.open()
    for page in original:
        pixmap = page.get_pixmap(dpi=DPI, colorspace=pymupdf.csGRAY)
        image = Image.frombytes('L', (pixmap.width, pixmap.height), pixmap.samples)
        image = image.point(lambda v: 255 if v > THRESHOLD else 0).convert('1')
        png = io.BytesIO()
        image.save(png, 'PNG')
        new = scanned.new_page(width=page.rect.width, height=page.rect.height)
        new.insert_image(new.rect, stream=png.getvalue())
    scanned.set_metadata({'producer': 'pii.generate.pdf', 'title': source.stem})
    data = scanned.tobytes(garbage=4, deflate=True)
    target.write_bytes(data)
    assert not ''.join(p.get_text() for p in pymupdf.open(target)).strip(), f'{target} still has text'
    return {'doc_id': source.stem, 'pages': len(original), 'bytes': len(data), 'fits_request': len(data) <= REQUEST_LIMIT}


def scan_pdfs(folder):
    out = folder / 'pdf_scan'
    out.mkdir(exist_ok=True)
    jobs = [(p, out / p.name) for p in sorted((folder / 'pdf').glob('*.pdf'))]
    with ProcessPoolExecutor() as pool:
        rows = list(pool.map(scan, jobs, chunksize=8))
    summary = {'dpi': DPI, 'mode': '1-bit', 'threshold': THRESHOLD, 'documents': rows}
    (out / 'scan_manifest.json').write_text(json.dumps(summary, indent=1) + '\n')
    too_big = sum(not r['fits_request'] for r in rows)
    if too_big:
        print(f'  warning: {too_big} scans are over the inspect request size limit')
    return len(rows)


def main():
    for folder in map(Path, sys.argv[1:]):
        print(f'{folder}: {print_pdfs(folder)} PDFs, {scan_pdfs(folder)} scans')


if __name__ == '__main__':
    main()
