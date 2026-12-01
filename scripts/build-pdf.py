#!/usr/bin/env python3
"""Build the Low Level Design PDF (docs/DAI-Hub-LLD.pdf) from README.md.

Used by the lld-pdf GitHub workflow. Needs: pip markdown and pymupdf, mermaid.min.js, and a Chrome or Chromium
(environment variable CHROME, default google-chrome).

    python scripts/build-pdf.py --mermaid <path to mermaid.min.js> [--out docs/DAI-Hub-LLD.pdf]
"""
import argparse, base64, datetime, os, pathlib, re, shlex, subprocess, sys, tempfile

import fitz  # PyMuPDF
import markdown

REPO = pathlib.Path(__file__).resolve().parent.parent
WEB = 'https://github.com/equinix-svc/svc-helm-daihub/blob/main/'
CSS = """
@page{size:A4;margin:15mm 13mm 17mm}
body{margin:0;font:10pt/1.45 "Carlito",Arial,sans-serif;color:#1E1E1E;-webkit-print-color-adjust:exact;print-color-adjust:exact}
.cover{border-bottom:3px solid #46005F;padding-bottom:8px;margin-bottom:14px}
.cover b{display:block;font-size:19pt;color:#46005F}.cover span{color:#5A5560}
h1{font-size:15pt;color:#46005F;margin:10px 0 6px} h2{font-size:14pt;color:#46005F;margin:18px 0 8px;border-bottom:1px solid #CFC3D8;padding-bottom:3px}
h3{font-size:11.5pt;color:#46005F;margin:12px 0 6px}
h1,h2,h3{break-after:avoid;break-inside:avoid}
p,li,pre,tr,.mmd{break-inside:avoid} p{orphans:3;widows:3}
a{color:#46005F;text-decoration:none}
table{border-collapse:collapse;width:100%;font-size:8.8pt;margin:6px 0 10px}
thead{display:table-header-group}
th{background:#111;color:#fff;text-align:left;padding:3px 6px} td{border:1px solid #CFC3D8;padding:3px 6px;vertical-align:top}
tbody tr:nth-child(even) td{background:#F1E8F7}
code{font:8.3pt "DejaVu Sans Mono",monospace;overflow-wrap:break-word}
table.params{table-layout:fixed;font-size:8.2pt} table.params code{font-size:6.8pt;overflow-wrap:anywhere}
table.params th{padding:3px 4px;font-size:7.6pt} table.params td{padding:3px 4px}
table.params th:nth-child(1){width:21%} table.params th:nth-child(2){width:8%} table.params th:nth-child(3){width:11%}
table.params th:nth-child(4){width:10%} table.params th:nth-child(5){width:15%}
pre{background:#F6F4F8;border:1px solid #CFC3D8;border-radius:4px;padding:7px 9px;white-space:pre-wrap;overflow-wrap:anywhere}
pre code{font-size:8pt}
pre.mermaid{background:#fff;border:1px solid #CFC3D8;text-align:center}
pre.mermaid svg{max-height:105mm;height:auto;margin:0 auto}
img{max-width:100%}
"""
THEME = ('{primaryColor:"#F1E8F7",primaryBorderColor:"#46005F",primaryTextColor:"#1E1E1E",lineColor:"#7A3E96",'
         'fontFamily:"Arial",fontSize:"14px",clusterBkg:"#FBF8FD",clusterBorder:"#7A3E96"}')


def readme_date():
    """Date of the last commit that touched README.md, so an unchanged page keeps its date."""
    out = subprocess.run(['git', '-C', str(REPO), 'log', '-1', '--format=%cs', '--', 'README.md'],
                         capture_output=True, text=True).stdout.strip()
    day = datetime.date.fromisoformat(out) if out else datetime.date.today()
    return day.strftime('%d %B %Y')


def to_html(mermaid_js):
    md = (REPO / 'README.md').read_text(encoding='utf-8')
    md = re.sub(r'(?m)^PDF version of this page.*\n\n?', '', md)  # no self-link inside the PDF
    diagrams = []

    def stash(match):
        diagrams.append(match.group(1))
        return f'\n<div class="mmd">@@MMD{len(diagrams) - 1}@@</div>\n'

    md = re.sub(r'^```mermaid\n(.*?)^```$', stash, md, flags=re.S | re.M)
    slug = lambda value, sep: re.sub(r'[^\w\- ]', '', value.strip().lower()).replace(' ', sep)  # GitHub-style anchors
    body = markdown.markdown(md, extensions=['tables', 'fenced_code', 'toc'],
                             extension_configs={'toc': {'slugify': slug}})
    logo = base64.b64encode((REPO / 'assets/logo.svg').read_bytes()).decode()
    body = body.replace('src="assets/logo.svg"', f'src="data:image/svg+xml;base64,{logo}"')
    body = re.sub(r'href="(?!https?:|#|mailto:)([^"]+)"', lambda m: f'href="{WEB}{m.group(1)}"', body)
    body = re.sub(r'<table>(?=\s*<thead>\s*<tr>\s*<th>Parameter</th>)', '<table class="params">', body)
    for i, text in enumerate(diagrams):
        escaped = text.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
        body = body.replace(f'@@MMD{i}@@', f'<pre class="mermaid">{escaped}</pre>')
    js = pathlib.Path(mermaid_js).read_text(encoding='utf-8').replace('</script', '<\\/script')
    run = ('mermaid.initialize({startOnLoad:false,theme:"base",themeVariables:' + THEME + '});'
           'mermaid.run().then(()=>document.documentElement.setAttribute("data-mmd",'
           'document.querySelectorAll("pre.mermaid svg").length))'
           '.catch(e=>document.documentElement.setAttribute("data-mmd","error "+e.message));')
    html = ('<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Distributed AI Hub - Low Level Design'
            f'</title><style>{CSS}</style></head><body><div class="cover"><b>Distributed AI Hub: Low Level Design (LLD)</b>'
            f'<span>From the README of equinix-svc/svc-helm-daihub · {readme_date()}</span></div>\n{body}\n'
            f'<script>{js}</script><script>{run}</script></body></html>')
    return html, len(diagrams)


def chrome(*args):
    cmd = shlex.split(os.environ.get('CHROME', 'google-chrome'))
    cmd += ['--headless', '--no-sandbox', '--disable-gpu', '--virtual-time-budget=30000', *args]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=300, check=True).stdout


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--mermaid', required=True, help='path to mermaid.min.js')
    ap.add_argument('--out', default=str(REPO / 'docs/DAI-Hub-LLD.pdf'))
    args = ap.parse_args()
    html, count = to_html(args.mermaid)
    with tempfile.TemporaryDirectory() as tmp:
        page, raw = pathlib.Path(tmp, 'lld.html'), pathlib.Path(tmp, 'lld.pdf')
        page.write_text(html, encoding='utf-8')
        os.chmod(tmp, 0o755)
        found = re.search(r'<html[^>]*data-mmd="([^"]*)"', chrome('--dump-dom', page.as_uri()))
        if not found or found.group(1) != str(count):
            sys.exit(f'diagrams rendered: {found.group(1) if found else "none"}, expected {count}: PDF not written')
        chrome('--no-pdf-header-footer', f'--print-to-pdf={raw}', page.as_uri())
        doc = fitz.open(raw)
        grey = (0.43, 0.39, 0.47)
        for number, sheet in enumerate(doc, 1):  # footer added here so it does not depend on the Chrome version
            y = sheet.rect.height - 24
            sheet.insert_text((37, y), 'Distributed AI Hub · Low Level Design', fontsize=8, color=grey)
            sheet.insert_text((sheet.rect.width - 70, y), f'{number} / {doc.page_count}', fontsize=8, color=grey)
        doc.set_metadata({'title': 'Distributed AI Hub - Low Level Design'})
        doc.del_xml_metadata()
        out = pathlib.Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        doc.save(out, garbage=3, deflate=True)
        print(f'{out}: {doc.page_count} pages, {count} diagrams')


if __name__ == '__main__':
    main()
