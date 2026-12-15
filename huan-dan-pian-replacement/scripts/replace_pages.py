#!/usr/bin/env python3
"""Replace explicitly mapped PDF pages and verify all resulting page renders."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import zipfile

from pypdf import PdfReader, PdfWriter
import pypdfium2 as pdfium


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--original', required=True, type=Path)
    parser.add_argument('--mapping', required=True, type=Path, help='JSON: {"replacements": [{"source": "...", "source_page": 1, "target_page": 1, "printed_page": "..."}]}')
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--zip', type=Path, help='Optional ZIP output')
    args = parser.parse_args()
    original = args.original.resolve()
    output = args.output.resolve()
    data = json.loads(args.mapping.read_text(encoding='utf-8-sig'))
    entries = data['replacements']
    if not entries:
        raise ValueError('No replacements specified')
    readers = {original: PdfReader(original)}
    mapping = {}
    for item in entries:
        path = Path(item['source'])
        path = (args.mapping.resolve().parent / path).resolve() if not path.is_absolute() else path.resolve()
        if path not in readers:
            readers[path] = PdfReader(path)
        sp, tp = item['source_page'], item['target_page']
        if type(sp) is not int or type(tp) is not int or not 1 <= sp <= len(readers[path].pages) or not 1 <= tp <= len(readers[original].pages):
            raise ValueError(f'Invalid page number: {item}')
        if tp in mapping:
            raise ValueError(f'Duplicate target page: {tp}')
        mapping[tp] = (path, sp - 1)
    if output in readers:
        raise ValueError('Output must not overwrite any input')
    if args.zip and args.zip.resolve() in {*readers, output}:
        raise ValueError('ZIP path must differ from all input and output PDF paths')
    for path, reader in readers.items():
        root = reader.trailer['/Root']
        if '/AcroForm' in root or '/Perms' in root or '/Outlines' in root:
            raise ValueError(f'Document has form, signature permissions or bookmarks; use a preservation-aware workflow: {path}')
        if any('/Annots' in p for p in reader.pages):
            raise ValueError(f'Document contains annotations; use a preservation-aware workflow: {path}')
    output.parent.mkdir(parents=True, exist_ok=True)
    writer = PdfWriter()
    for index, page in enumerate(readers[original].pages, 1):
        path, si = mapping.get(index, (original, index - 1))
        writer.add_page(readers[path].pages[si])
    with output.open('wb') as f:
        writer.write(f)
    result = PdfReader(output)
    if len(result.pages) != len(readers[original].pages):
        raise RuntimeError('Output page count differs')
    rendered_sources = {path: pdfium.PdfDocument(str(path)) for path in readers}
    rendered_output = pdfium.PdfDocument(str(output))
    def digest(page):
        image = page.render(scale=0.5).to_pil().convert('RGB')
        return image.size, hashlib.sha256(image.tobytes()).digest()
    for index, actual in enumerate(result.pages, 1):
        path, si = mapping.get(index, (original, index - 1))
        expected = readers[path].pages[si]
        for attr in ('mediabox', 'cropbox', 'bleedbox', 'trimbox', 'artbox'):
            if list(getattr(actual, attr)) != list(getattr(expected, attr)):
                raise RuntimeError(f'Page {index}: {attr} differs')
        if actual.get('/Rotate', 0) != expected.get('/Rotate', 0):
            raise RuntimeError(f'Page {index}: rotation differs')
        if digest(rendered_output[index - 1]) != digest(rendered_sources[path][si]):
            raise RuntimeError(f'Page {index}: rendering differs')
    if args.zip:
        args.zip.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(args.zip, 'w', zipfile.ZIP_DEFLATED) as z:
            z.write(output, arcname=output.name)
        with zipfile.ZipFile(args.zip) as z:
            if z.testzip() is not None:
                raise RuntimeError('ZIP integrity check failed')
    print(json.dumps({'output': str(output), 'page_count': len(result.pages), 'verified_pages': len(result.pages), 'replacements': entries, 'zip': str(args.zip) if args.zip else None}, ensure_ascii=False, indent=2))

if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        sys.exit(1)
