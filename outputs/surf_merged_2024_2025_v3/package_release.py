"""Package current deliverables, excluding authoring intermediates and caches."""
from pathlib import Path
import json,hashlib,zipfile,argparse

def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def main(root):
    checks=json.loads((root/'verification.json').read_text());repro=json.loads((root/'reproducibility.json').read_text())
    assert checks['pass'] and checks.get('Excel_summary_matches_CSV') and repro['all_match']
    book=root/'Surf_Seasons_SYNTHETIC_2024_2025_v3_MERGED.xlsx';assert book.exists()
    excluded={'workbook_payload.json','edit_payload.json','workbook_data.json','delivery_manifest.json','delivery_verification.json'}
    files=[]
    for p in root.rglob('*'):
        if not p.is_file() or p.is_symlink():continue
        relative=p.relative_to(root)
        if any(x in relative.parts for x in ['node_modules','__pycache__','previews']):continue
        if p.suffix in ['.zip','.log','.ndjson'] or p.name in excluded:continue
        files.append(p)
    manifest={str(p.relative_to(root)):dict(bytes=p.stat().st_size,sha256=sha(p)) for p in sorted(files)}
    mp=root/'delivery_manifest.json';mp.write_text(json.dumps(manifest,ensure_ascii=False,indent=2));files.append(mp)
    archive=root/'Surf_Seasons_SYNTHETIC_v3_MERGED_Complete.zip'
    with zipfile.ZipFile(archive,'w',zipfile.ZIP_DEFLATED,compresslevel=7) as z:
        for p in files:z.write(p,p.relative_to(root))
    with zipfile.ZipFile(archive) as z:
        assert z.testzip() is None
        assert all(hashlib.sha256(z.read(name)).hexdigest()==meta['sha256'] for name,meta in manifest.items())
    status=dict(pass_checks=True,archive_integrity=True,manifest_matches=True,files=len(files),archive_bytes=archive.stat().st_size,archive_sha256=sha(archive),workbook_sha256=sha(book),csv_sha256=sha(root/'surf_seasons_external_2024_2025.csv'))
    (root/'delivery_verification.json').write_text(json.dumps(status,indent=2));print(json.dumps(status,indent=2))

if __name__=='__main__':
    a=argparse.ArgumentParser();a.add_argument('--root',type=Path,default=Path(__file__).resolve().parent);main(a.parse_args().root)
