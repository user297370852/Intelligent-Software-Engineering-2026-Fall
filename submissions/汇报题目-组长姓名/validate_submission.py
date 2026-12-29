"""Offline compliance checks for this group directory; never prints secrets."""
import argparse
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FORBIDDEN_PARTS = {'.git', '.venv', 'venv', 'node_modules', 'site-packages',
                   '__pycache__', '.cache', 'build', 'dist', 'target'}
GENERIC_SECRET = re.compile(
    r'(?:sk-[A-Za-z0-9_-]{20,}|ark-[A-Za-z0-9_-]{20,}|AIza[0-9A-Za-z_-]{30,}|'
    r'AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{30,}|eyJ[A-Za-z0-9_-]{20,}\.)')
LINK = re.compile(r'(?<!!)\[[^]]+\]\(([^)]+)\)')
EMAIL = re.compile(r'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}')


def secrets_from_json(path):
    data = json.loads(path.read_text(encoding='utf-8'))
    found = set()

    def walk(value, key=''):
        if isinstance(value, dict):
            for k, v in value.items():
                walk(v, str(k).lower())
        elif isinstance(value, list):
            for item in value:
                walk(item, key)
        elif isinstance(value, str) and len(value) >= 16 and any(
                word in key for word in ('key', 'token', 'secret', 'password', 'credential')):
            found.add(value)
    walk(data)
    return found


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--known-secrets-file', type=Path)
    parser.add_argument('--require-slides', action='store_true')
    args = parser.parse_args()
    errors = []
    if args.require_slides and not (ROOT / 'slides/slides.pptx').is_file():
        errors.append('slides/slides.pptx is required for final submission')
    for required in ('README.md', 'CONTRIBUTIONS.md', 'code', 'artifacts', 'slides'):
        if not (ROOT / required).exists():
            errors.append(f'missing {required}')

    files = [p for p in ROOT.rglob('*') if p.is_file()]
    for path in files:
        rel = path.relative_to(ROOT)
        if any(part in FORBIDDEN_PARTS for part in rel.parts):
            errors.append(f'forbidden dependency/cache path: {rel}')
        if path.name in ('models.json', '.env') or path.suffix in ('.pptx', '.zip', '.tar', '.gz', '.lz4'):
            errors.append(f'forbidden or review-required file: {rel}')
        if path.stat().st_size > 50 * 1024 * 1024:
            errors.append(f'file over 50 MiB: {rel}')

    known = secrets_from_json(args.known_secrets_file) if args.known_secrets_file else set()
    for path in files:
        raw = path.read_bytes()
        for secret in known:
            if secret.encode() in raw:
                errors.append(f'known credential found in {path.relative_to(ROOT)}')
        try:
            text = raw.decode('utf-8')
        except UnicodeDecodeError:
            continue
        match = GENERIC_SECRET.search(text)
        if match:
            errors.append(f'generic secret pattern in {path.relative_to(ROOT)}')
        for email in set(EMAIL.findall(text)):
            # Benchmark filenames (case@000.txt) and RFC example identities are not contacts.
            if (email.endswith(('.txt', '.json', '.md', '.py', '.rb', '.png', '.log'))
                    or email.endswith('@users.noreply.github.com')
                    or email.lower().endswith('@example.com')):
                continue
            errors.append(f'contact-like email in {path.relative_to(ROOT)}: {email}')

    docs = [ROOT / 'README.md', ROOT / 'CONTRIBUTIONS.md',
            ROOT / 'code/README.md', ROOT / 'code/icae-qa/README.md',
            ROOT / 'code/icae-qa/qa_experiment/README.md',
            ROOT / 'artifacts/README.md', ROOT / 'artifacts/icae-qa/README.md']
    for doc in docs:
        for match in LINK.finditer(doc.read_text(encoding='utf-8')):
            target = match.group(1).split('#')[0]
            if not target or '://' in target or target.startswith('mailto:'):
                continue
            resolved = (doc.parent / target).resolve()
            if not resolved.exists() and target != 'slides/slides.pptx':
                errors.append(f'broken link in {doc.relative_to(ROOT)}: {target}')

    report = ROOT / 'artifacts/icae-qa/results/qa003_controlled_20261110_ark/report.json'
    groups = json.loads(report.read_text(encoding='utf-8'))['groups']
    actual = {g: round(v['overall_hidden_enhanced']['rate'] * 26, 1) for g, v in groups.items()}
    expected = {'A': 0.0, 'B': 0.0, 'C': 1.0, 'D': 14.0, 'E': 20.7}
    if actual != expected:
        errors.append(f'controlled scores changed: {actual}')

    if errors:
        raise SystemExit('\n'.join(errors))
    print(f'PASS: {len(files)} files; links, score integrity, dependency paths and secret checks passed')


if __name__ == '__main__':
    main()
