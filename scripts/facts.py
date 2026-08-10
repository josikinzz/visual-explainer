#!/usr/bin/env python3
"""
Fact ledger for html-craft pages.

A generated page states its evidence inline, but the page cannot know when a
claim goes stale. This ledger gives every verified claim an id, a source, and a
lifecycle that outlives the page that cited it. A page cites a fact by putting
`data-fact="<id>"` on the element carrying the claim; `verify` then checks that
page against the ledger and reports any claim that was retracted since.

The ledger is append-only JSONL at ~/.agent/diagrams/facts.jsonl — one record
per line. Retraction appends a `void` record for the same id with a reason; the
earlier record stays on disk. A fact's current state is its most recent record,
so history is never rewritten and nothing is ever lost.

Usage:
    python3 facts.py add --claim "..." --source "worker.ts:45" \
                         --verified-by "rg -c retry worker.ts" \
                         [--id slug] [--repo NAME] [--commit SHA] [--verified-at DATE]
    python3 facts.py void <id> --reason "..."
    python3 facts.py list [--status active|void] [--repo NAME]
    python3 facts.py show <id>
    python3 facts.py verify page.html [--quiet]
    ... any subcommand takes --ledger PATH to use a ledger elsewhere

`verify` exits 1 when the page cites a voided fact, so it can gate a delivery
step. Exit codes: 0 = clean, 1 = FAIL found, 2 = bad usage or unreadable file.
"""

import argparse
import datetime
import json
import os
import re
import sys

DEFAULT_LEDGER = os.path.expanduser('~/.agent/diagrams/facts.jsonl')

# Dropped when a claim is turned into an id — they pad the slug without
# telling a reader which fact it is.
STOPWORDS = {
    'a', 'an', 'and', 'are', 'as', 'at', 'be', 'by', 'for', 'from', 'has',
    'have', 'in', 'is', 'it', 'its', 'of', 'on', 'or', 'that', 'the', 'their',
    'this', 'to', 'was', 'were', 'with',
}

ID_WORDS = 6
ID_MAX = 48

# --------------------------------------------------------------- ledger i/o


def today():
    return datetime.date.today().isoformat()


def read_ledger(path):
    """
    Return (records, findings).

    `records` is every well-formed record in file order. `findings` names each
    line that could not be read, so a malformed line is reported and skipped
    rather than crashing the run or being rewritten away.
    """
    records, findings = [], []
    if not os.path.exists(path):
        return records, findings
    try:
        with open(path, encoding='utf-8', errors='replace') as fh:
            for lineno, line in enumerate(fh, 1):
                text = line.strip()
                if not text:
                    continue
                try:
                    rec = json.loads(text)
                except ValueError as exc:
                    findings.append((lineno, f'not JSON ({exc.args[0][:48]})'))
                    continue
                if not isinstance(rec, dict):
                    findings.append((lineno, 'not a JSON object'))
                    continue
                if not isinstance(rec.get('id'), str) or not rec['id']:
                    findings.append((lineno, 'missing "id"'))
                    continue
                if rec.get('status') not in ('active', 'void'):
                    findings.append((lineno, f'bad "status": {rec.get("status")!r}'))
                    continue
                rec['_line'] = lineno
                records.append(rec)
    except OSError as exc:
        findings.append((0, f'cannot read ledger: {exc}'))
    return records, findings


def append_record(path, record):
    """Append one complete line. Append mode plus one write keeps concurrent
    single-user appends from interleaving inside a record."""
    parent = os.path.dirname(os.path.abspath(path))
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False, sort_keys=False) + '\n'
    with open(path, 'a', encoding='utf-8') as fh:
        fh.write(line)


def current_state(records):
    """Map id -> its most recent record. Later lines supersede earlier ones."""
    state = {}
    for rec in records:
        state[rec['id']] = rec
    return state


def history(records, fact_id):
    return [r for r in records if r['id'] == fact_id]

# ------------------------------------------------------------------ id slugs


def slugify(claim):
    words = re.split(r'[^a-z0-9]+', claim.lower())
    words = [w for w in words if w and w not in STOPWORDS]
    if not words:
        words = [w for w in re.split(r'[^a-z0-9]+', claim.lower()) if w]
    slug = '-'.join(words[:ID_WORDS])[:ID_MAX].strip('-')
    return slug or 'fact'


def unique_id(base, taken):
    if base not in taken:
        return base
    n = 2
    while f'{base}-{n}' in taken:
        n += 1
    return f'{base}-{n}'

# ------------------------------------------------------------------ printing


def print_findings(findings, path):
    if not findings:
        return
    print('\n  Ledger findings:')
    for lineno, reason in findings:
        where = f'line {lineno}' if lineno else path
        print(f'    WARN  {where} skipped — {reason}')


def one_line(rec, id_width=0):
    bits = [f'{rec["status"]:6}', f'{rec["id"]:<{id_width}}']
    if rec.get('verified_at'):
        bits.append(rec['verified_at'])
    if rec.get('repo'):
        bits.append(f'[{rec["repo"]}]')
    line = '  '.join(bits) + f'  {rec.get("claim", "")}'
    if rec['status'] == 'void' and rec.get('reason'):
        line += f'  — void: {rec["reason"]}'
    return line


FIELD_ORDER = ['claim', 'source', 'verified_at', 'verified_by', 'repo',
               'commit', 'status', 'reason']


def print_record(rec, indent='          '):
    for key in FIELD_ORDER:
        value = rec.get(key)
        if value not in (None, ''):
            print(f'{indent}{key}: {value}')
    for key in sorted(rec):
        if key in FIELD_ORDER or key in ('id', '_line'):
            continue
        print(f'{indent}{key}: {rec[key]}')

# --------------------------------------------------------------- subcommands


def cmd_add(args):
    records, findings = read_ledger(args.ledger)
    print_findings(findings, args.ledger)
    taken = {r['id'] for r in records}

    claim = args.claim.strip()
    if not claim:
        print('add: --claim cannot be empty', file=sys.stderr)
        return 2

    if args.id:
        fact_id = args.id.strip()
        reasserts = fact_id in taken
    else:
        fact_id = unique_id(slugify(claim), taken)
        reasserts = False

    record = {'id': fact_id, 'claim': claim, 'status': 'active'}
    if args.source:
        record['source'] = args.source
    record['verified_at'] = args.verified_at or today()
    if args.verified_by:
        record['verified_by'] = args.verified_by
    if args.repo:
        record['repo'] = args.repo
    if args.commit:
        record['commit'] = args.commit

    try:
        append_record(args.ledger, record)
    except OSError as exc:
        print(f'add: cannot write ledger: {exc}', file=sys.stderr)
        return 2

    print(f'\n  {args.ledger}\n')
    print(f'    PASS  {fact_id}')
    print_record(record)
    if reasserts:
        prev = current_state(records).get(fact_id)
        note = 'revives a voided fact' if prev and prev['status'] == 'void' \
            else 're-verifies an existing fact'
        print(f'          note: {note} — earlier records stay in the ledger')
    total = len({r['id'] for r in records} | {fact_id})
    print(f'\n  1 record appended · {total} fact(s) in ledger\n')
    return 0


def cmd_void(args):
    records, findings = read_ledger(args.ledger)
    print_findings(findings, args.ledger)
    state = current_state(records)

    if args.id not in state:
        print(f'void: no fact recorded with id {args.id!r} — '
              f'run `facts.py list` to see what the ledger holds', file=sys.stderr)
        return 2

    prior = state[args.id]
    record = {
        'id': args.id,
        'claim': prior.get('claim', ''),
        'status': 'void',
        'reason': args.reason,
        'verified_at': args.verified_at or today(),
    }
    if prior.get('source'):
        record['source'] = prior['source']
    if args.verified_by:
        record['verified_by'] = args.verified_by
    if args.repo or prior.get('repo'):
        record['repo'] = args.repo or prior['repo']
    if args.commit:
        record['commit'] = args.commit

    try:
        append_record(args.ledger, record)
    except OSError as exc:
        print(f'void: cannot write ledger: {exc}', file=sys.stderr)
        return 2

    print(f'\n  {args.ledger}\n')
    print(f'    VOID  {args.id}')
    print_record(record)
    if prior['status'] == 'void':
        print('          note: this fact was already void — both records stay')
    print('\n  1 record appended · earlier records untouched\n')
    return 0


def cmd_list(args):
    records, findings = read_ledger(args.ledger)
    print_findings(findings, args.ledger)
    state = current_state(records)

    rows = sorted(state.values(), key=lambda r: r['_line'], reverse=True)
    if args.status:
        rows = [r for r in rows if r['status'] == args.status]
    if args.repo:
        rows = [r for r in rows if r.get('repo') == args.repo]

    print(f'\n  {args.ledger}\n')
    if not rows:
        print('    no facts match\n')
        return 0
    id_width = max(len(r['id']) for r in rows)
    for rec in rows:
        print(f'    {one_line(rec, id_width)}')
    active = sum(1 for r in rows if r['status'] == 'active')
    print(f'\n  {len(rows)} fact(s) · {active} active · {len(rows) - active} void\n')
    return 0


def cmd_show(args):
    records, findings = read_ledger(args.ledger)
    print_findings(findings, args.ledger)

    entries = history(records, args.id)
    if not entries:
        print(f'show: no fact recorded with id {args.id!r}', file=sys.stderr)
        return 2

    print(f'\n  {args.id} — {len(entries)} record(s), oldest first\n')
    for rec in entries:
        print(f'    line {rec["_line"]}  {rec["status"]}')
        print_record(rec)
        print()
    print(f'  current status: {entries[-1]["status"]}\n')
    return 0


FACT_ATTR = re.compile(r'data-fact\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([\w.:/-]+))', re.I)


def extract_fact_ids(html):
    """Return [(id, count)] in first-seen order."""
    order, counts = [], {}
    for m in FACT_ATTR.finditer(html):
        raw = m.group(1) or m.group(2) or m.group(3) or ''
        for fact_id in raw.split():
            if fact_id not in counts:
                order.append(fact_id)
                counts[fact_id] = 0
            counts[fact_id] += 1
    return [(fact_id, counts[fact_id]) for fact_id in order]


def cmd_verify(args):
    if not os.path.exists(args.file):
        print(f'no such file: {args.file}', file=sys.stderr)
        return 2
    with open(args.file, encoding='utf-8', errors='replace') as fh:
        html = fh.read()

    records, findings = read_ledger(args.ledger)
    print_findings(findings, args.ledger)
    state = current_state(records)

    cited = extract_fact_ids(html)
    print(f'\n  {os.path.basename(args.file)} — {len(cited)} cited fact(s) '
          f'against {args.ledger}\n')
    if not cited:
        print('    no data-fact citations found — the page cites no ledger fact\n')
        return 0

    fails = warns = 0
    for fact_id, count in cited:
        rec = state.get(fact_id)
        times = f' ×{count}' if count > 1 else ''
        if rec is None:
            warns += 1
            verdict = 'WARN'
            detail = 'not in the ledger — uncited provenance'
        elif rec['status'] == 'void':
            fails += 1
            verdict = 'FAIL'
            detail = f'voided {rec.get("verified_at", "?")} — {rec.get("reason", "no reason recorded")}'
        else:
            verdict = 'PASS'
            detail = f'active · {rec.get("source", "no source recorded")}'
        if args.quiet and verdict != 'FAIL':
            continue
        print(f'    {verdict:4}  {fact_id}{times}')
        print(f'          {detail}')
        if rec is not None and rec.get('claim'):
            print(f'          claim: {rec["claim"]}')

    print(f'\n  {len(cited)} citation(s) checked · {fails} fail · {warns} warn')
    if fails == 0 and warns == 0:
        print('  clean\n')
    else:
        print('  A FAIL means the page repeats a retracted claim — correct the page '
              'or\n  re-verify the fact. A WARN means the claim has no ledger entry — '
              'record it\n  with `facts.py add`.\n')
    return 1 if fails else 0

# ------------------------------------------------------------------- wiring


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument('--ledger', default=DEFAULT_LEDGER,
                        help=f'ledger path (default: {DEFAULT_LEDGER})')
    sub = ap.add_subparsers(dest='command')

    p_add = sub.add_parser('add', parents=[common], help='append an active fact')
    p_add.add_argument('--claim', required=True, help='the assertion, one sentence')
    p_add.add_argument('--source', help='file:line, command, commit, or document')
    p_add.add_argument('--verified-by', dest='verified_by',
                       help='the command or agent that established it')
    p_add.add_argument('--verified-at', dest='verified_at', help='ISO date (default: today)')
    p_add.add_argument('--repo', help='repository name')
    p_add.add_argument('--commit', help='commit the claim was verified against')
    p_add.add_argument('--id', help='explicit id (default: a slug of the claim)')
    p_add.set_defaults(func=cmd_add)

    p_void = sub.add_parser('void', parents=[common], help='retract a fact')
    p_void.add_argument('id')
    p_void.add_argument('--reason', required=True, help='why the fact no longer holds')
    p_void.add_argument('--verified-at', dest='verified_at', help='ISO date (default: today)')
    p_void.add_argument('--verified-by', dest='verified_by',
                        help='the command or agent that disproved it')
    p_void.add_argument('--repo')
    p_void.add_argument('--commit')
    p_void.set_defaults(func=cmd_void)

    p_list = sub.add_parser('list', parents=[common], help='current state, newest first')
    p_list.add_argument('--status', choices=['active', 'void'])
    p_list.add_argument('--repo')
    p_list.set_defaults(func=cmd_list)

    p_show = sub.add_parser('show', parents=[common], help='full history of one fact')
    p_show.add_argument('id')
    p_show.set_defaults(func=cmd_show)

    p_verify = sub.add_parser('verify', parents=[common],
                              help='check a page\'s data-fact citations')
    p_verify.add_argument('file')
    p_verify.add_argument('--quiet', action='store_true', help='only show FAIL rows')
    p_verify.set_defaults(func=cmd_verify)

    args = ap.parse_args()
    if not args.command:
        ap.print_help()
        return 2
    return args.func(args)


if __name__ == '__main__':
    sys.exit(main())
