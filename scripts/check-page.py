#!/usr/bin/env python3
"""
Structure checker for html-craft pages.

Reads a generated self-contained HTML file and runs the mechanical half of the
Verify step: the head is complete, nothing loads off the local disk, every font
weight the CSS asks for is a weight the <link> actually loads (the faux-bold
trap), both themes define the same tokens, the markup and its JS agree on IDs,
and the page is static and print-like rather than animated.

Color is not checked here — that is check-contrast.py's job.

Usage:
    python3 check-page.py page.html
    python3 check-page.py page.html other.html      # many files at once
    python3 check-page.py page.html --quiet         # only FAIL rows
    python3 check-page.py page.html --strict        # exit 1 on WARN too

Exit status is 1 when any FAIL is found, so it can gate a delivery step.
"""

import argparse
import os
import re
import sys
import urllib.parse

GENERIC_FAMILIES = {
    'serif', 'sans-serif', 'monospace', 'cursive', 'fantasy', 'system-ui',
    'ui-serif', 'ui-sans-serif', 'ui-monospace', 'ui-rounded', 'math',
    'emoji', 'fangsong',
}

NAMED_WEIGHTS = {'bold': 700, 'normal': 400}
IGNORED_WEIGHTS = {'inherit', 'bolder', 'lighter', 'initial', 'unset', 'revert'}

# rel values that put an icon in the browser tab
ICON_REL = re.compile(r'\b(?:shortcut\s+)?icon\b', re.I)

# ---------------------------------------------------------------- primitives


def mask(text, pattern, flags=0):
    """Blank out every match with spaces, preserving length and line breaks."""
    return re.sub(pattern,
                  lambda m: re.sub(r'[^\n]', ' ', m.group(0)),
                  text, flags=flags)


def line_of(text, offset):
    return text.count('\n', 0, max(0, offset)) + 1


def split_top(value, sep=','):
    """Split on `sep` at paren depth 0, respecting quotes."""
    out, cur, depth, quote = [], '', 0, None
    for ch in value:
        if quote:
            cur += ch
            if ch == quote:
                quote = None
            continue
        if ch in '"\'':
            quote = ch
            cur += ch
            continue
        if ch == '(':
            depth += 1
        elif ch == ')':
            depth = max(0, depth - 1)
        if ch == sep and depth == 0:
            out.append(cur)
            cur = ''
        else:
            cur += ch
    out.append(cur)
    return [p.strip() for p in out]


def iter_rules(css, offset=0, context=()):
    """
    Yield (selector, body, sel_offset, body_offset, context) for every brace
    block in a stylesheet. @media/@supports/@container/@layer bodies recurse and
    carry their prelude in `context`; @keyframes and @font-face are yielded whole.
    Tolerant of minification and of one level of CSS nesting.
    """
    i, n, start = 0, len(css), 0
    while i < n:
        ch = css[i]
        if ch == '{':
            prelude = css[start:i]
            depth, j = 1, i + 1
            while j < n and depth:
                if css[j] == '{':
                    depth += 1
                elif css[j] == '}':
                    depth -= 1
                j += 1
            body = css[i + 1:j - 1] if depth == 0 else css[i + 1:]
            sel = ' '.join(prelude.split())
            body_off = offset + i + 1
            if sel.startswith('@'):
                keyword = sel.split(None, 1)[0].lower()
                if keyword in ('@media', '@supports', '@container', '@layer',
                               '@scope', '@document'):
                    for item in iter_rules(body, body_off, context + (sel,)):
                        yield item
                else:
                    yield (sel, body, offset + start, body_off, context)
            else:
                yield (sel, body, offset + start, body_off, context)
                if '{' in body and '}' in body:  # CSS nesting
                    for item in iter_rules(body, body_off, context + (sel,)):
                        yield item
            i = j
            start = j
        else:
            if ch == '}':
                start = i + 1
            i += 1


DECL_RE = re.compile(r'(?:^|[;{}])\s*(--?[\w-]+|[a-zA-Z-]+)\s*:\s*([^;{}]*)')


def decls(body, body_offset=0):
    """Yield (property, value, offset) for each declaration in a rule body."""
    for m in DECL_RE.finditer(body):
        prop = m.group(1).strip().lower()
        value = m.group(2).strip()
        if value:
            yield prop, value, body_offset + m.start(1)


def expand_vars(value, variables, _depth=0):
    """Substitute var(--x, fallback) chains until the value is literal."""
    if _depth > 8 or 'var(' not in value:
        return value
    out = re.sub(
        r'var\(\s*(--[\w-]+)\s*(?:,\s*([^()]*(?:\([^()]*\)[^()]*)*))?\)',
        lambda m: (variables.get(m.group(1))
                   or (m.group(2) or '')).strip() or m.group(0),
        value)
    if out == value:
        return out
    return expand_vars(out, variables, _depth + 1)


def font_stack(value, variables):
    """Resolve a font-family value into a list of family names."""
    value = expand_vars(value, variables)
    if 'var(' in value:
        return []
    value = re.sub(r'!\s*important', '', value, flags=re.I)
    families = []
    for part in split_top(value):
        part = part.strip().strip('"\'').strip()
        if part:
            families.append(part)
    return families

# ---------------------------------------------------------------- page model


class Page:
    """One parsed HTML file: raw text plus the CSS blocks and rules in it."""

    def __init__(self, path, html):
        self.path = path
        self.html = html
        # HTML comments blanked, offsets preserved
        self.markup = mask(html, r'<!--.*?-->', re.S)

        self.styles = []          # (css_text_with_comments_blanked, offset)
        for m in re.finditer(r'<style[^>]*>(.*?)</style>', html, re.S | re.I):
            self.styles.append((mask(m.group(1), r'/\*.*?\*/', re.S), m.start(1)))

        self.css = '\n'.join(text for text, _ in self.styles)

        self.rules = []           # (selector, body, sel_offset, body_offset, ctx)
        for text, off in self.styles:
            try:
                self.rules.extend(iter_rules(text, off))
            except Exception:      # a pathological stylesheet must not stop us
                pass

        self.variables = {}
        for _sel, body, _so, bo, _ctx in self.rules:
            for prop, value, _o in decls(body, bo):
                if prop.startswith('--'):
                    self.variables.setdefault(prop, value)

        head = re.search(r'<head[^>]*>(.*?)</head>', html, re.S | re.I)
        self.head = head.group(1) if head else ''
        self.head_offset = head.start(1) if head else 0
        self.has_head = head is not None

    def line(self, offset):
        return line_of(self.html, offset)


class Finding:
    def __init__(self, level, check, message, details=None):
        self.level = level
        self.check = check
        self.message = message
        self.details = details or []

# ------------------------------------------------------------------- checks


def check_favicon(page, out):
    """1. A <link rel="icon"> in <head> — without it the browser tab is blank."""
    region = page.head if page.has_head else page.markup
    found = False
    for m in re.finditer(r'<link\b[^>]*>', region, re.I):
        tag = m.group(0)
        rel = re.search(r'\brel\s*=\s*["\']?([^"\'>]+)', tag, re.I)
        if rel and ICON_REL.search(rel.group(1)):
            found = True
            break
    if not found:
        where = '<head>' if page.has_head else 'the document (no <head> found)'
        out.append(Finding('FAIL', 'favicon',
                           f'no <link rel="icon"> in {where} — the tab renders blank',
                           ['add the kit data-URI favicon next to the <title>']))


def check_head(page, out):
    """2. lang, charset, viewport, and a non-empty title."""
    missing = []
    html_tag = re.search(r'<html\b[^>]*>', page.markup, re.I)
    if not html_tag or not re.search(r'\blang\s*=\s*["\']?[a-zA-Z]', html_tag.group(0)):
        missing.append('<html lang="..."> attribute')
    if not re.search(r'<meta[^>]*\bcharset\s*=', page.markup, re.I):
        missing.append('<meta charset>')
    if not re.search(r'<meta[^>]*name\s*=\s*["\']?viewport', page.markup, re.I):
        missing.append('<meta name="viewport">')
    title = re.search(r'<title[^>]*>(.*?)</title>', page.markup, re.S | re.I)
    if not title:
        missing.append('<title>')
    elif not title.group(1).strip():
        missing.append('non-empty <title> (the tag is present but empty)')
    if missing:
        out.append(Finding('FAIL', 'head', f'{len(missing)} head requirement(s) missing',
                           missing))


ASSET_RE = re.compile(r'(?<![\w:-])(src|href)\s*=\s*("[^"]*"|\'[^\']*\')', re.I)
OK_SCHEMES = ('data:', 'https://', 'mailto:', 'tel:', 'blob:', 'about:blank',
              'javascript:void')


def check_self_contained(page, out):
    """3. Every src/href is a data: URI, an https:// URL, or a # fragment."""
    bad = []
    for m in ASSET_RE.finditer(page.markup):
        raw = m.group(2)[1:-1].strip()
        value = raw.replace('&amp;', '&')
        if not value or value.startswith('#'):
            continue
        low = value.lower()
        if low.startswith(OK_SCHEMES):
            continue
        if '${' in value or '{{' in value:      # runtime-built URL
            continue
        reason = ('http:// is not allowed — use https://'
                  if low.startswith('http://')
                  else 'local or external path — inline it as a data: URI')
        bad.append(f'line {page.line(m.start())}  {m.group(1)}="{value[:70]}"  ({reason})')
    if bad:
        out.append(Finding('FAIL', 'self-contained',
                           f'{len(bad)} reference(s) are neither data:, https:, nor #fragment',
                           bad[:12]))

# --- 4. font weights -------------------------------------------------------


class Loaded:
    """The weights one family actually loads: discrete values plus ranges."""

    def __init__(self):
        self.weights = set()
        self.ranges = []
        self.sources = set()

    def has(self, weight):
        if weight in self.weights:
            return True
        return any(lo <= weight <= hi for lo, hi in self.ranges)

    def describe(self):
        parts = [str(w) for w in sorted(self.weights)]
        parts += [f'{lo}..{hi}' for lo, hi in self.ranges]
        return ', '.join(parts) or 'nothing'


def _weight_token(token, loaded):
    token = token.strip()
    if '..' in token:
        lo, _, hi = token.partition('..')
        try:
            loaded.ranges.append((int(float(lo)), int(float(hi))))
        except ValueError:
            pass
        return
    try:
        loaded.weights.add(int(float(token)))
    except ValueError:
        pass


def parse_google_link(href):
    """Return {family: Loaded} for one fonts.googleapis.com stylesheet URL."""
    href = href.replace('&amp;', '&')
    query = href.split('?', 1)[1] if '?' in href else ''
    families = {}
    for part in query.split('&'):
        key, _, raw = part.partition('=')
        if key.lower() != 'family' or not raw:
            continue
        spec = urllib.parse.unquote_plus(raw)
        name, _, axes = spec.partition(':')
        name = name.strip()
        if not name:
            continue
        entry = families.setdefault(name, Loaded())
        if '@' in axes:
            axis_names, _, values = axes.partition('@')
            names = [a.strip().lower() for a in axis_names.split(',')]
            if 'wght' in names:
                index = names.index('wght')
                for tup in values.split(';'):
                    parts = tup.split(',')
                    if index < len(parts):
                        _weight_token(parts[index], entry)
        elif axes:
            # legacy /css?family=Name:400,700italic
            for token in re.split(r'[,;]', axes):
                token = re.sub(r'italic$', '', token.strip(), flags=re.I)
                if token.isdigit():
                    entry.weights.add(int(token))
        if not entry.weights and not entry.ranges:
            entry.weights.add(400)   # no wght axis: regular only
        entry.sources.add('google link')
    return families


def collect_loaded_fonts(page):
    families = {}

    def merge(name, other):
        entry = families.setdefault(name, Loaded())
        entry.weights |= other.weights
        entry.ranges += other.ranges
        entry.sources |= other.sources

    for m in re.finditer(
            r'<link\b[^>]*href\s*=\s*["\']([^"\']*fonts\.googleapis\.com[^"\']*)["\']',
            page.html, re.I):
        for name, entry in parse_google_link(m.group(1)).items():
            merge(name, entry)

    for sel, body, _so, bo, _ctx in page.rules:
        if not sel.lower().startswith('@font-face'):
            continue
        name, weight_value = None, '400'
        for prop, value, _o in decls(body, bo):
            if prop == 'font-family':
                stack = font_stack(value, page.variables)
                if stack:
                    name = stack[0]
            elif prop == 'font-weight':
                weight_value = value
        if not name:
            continue
        entry = Loaded()
        tokens = weight_value.replace('!important', '').split()
        if len(tokens) == 2:
            try:
                entry.ranges.append((int(float(tokens[0])), int(float(tokens[1]))))
            except ValueError:
                entry.weights.add(400)
        else:
            for token in tokens:
                key = token.lower()
                if key in NAMED_WEIGHTS:
                    entry.weights.add(NAMED_WEIGHTS[key])
                else:
                    _weight_token(token, entry)
        if not entry.weights and not entry.ranges:
            entry.weights.add(400)
        entry.sources.add('@font-face')
        merge(name, entry)

    return families


def _numeric_weight(value):
    value = value.replace('!important', '').strip().lower()
    if value in IGNORED_WEIGHTS:
        return None
    if value in NAMED_WEIGHTS:
        return NAMED_WEIGHTS[value]
    m = re.match(r'^(\d{2,4})$', value)
    return int(m.group(1)) if m else None


def _selector_parts(selector):
    return [p for p in (s.strip() for s in split_top(selector)) if p]


def collect_font_usage(page):
    """Return (selector -> families, [(selector, weight, offset)])."""
    families_by_sel, weight_uses = {}, []

    def add_family(sel, stack):
        if stack:
            families_by_sel.setdefault(sel, [])
            for fam in stack:
                if fam not in families_by_sel[sel]:
                    families_by_sel[sel].append(fam)

    for selector, body, _so, bo, _ctx in page.rules:
        if selector.startswith('@'):
            continue
        parts = _selector_parts(selector)
        for prop, value, offset in decls(body, bo):
            if prop == 'font-family':
                stack = font_stack(value, page.variables)
                for part in parts:
                    add_family(part, stack)
            elif prop == 'font-weight':
                weight = _numeric_weight(value)
                if weight is not None:
                    for part in parts:
                        weight_uses.append((part, weight, offset))
            elif prop == 'font':
                shorthand = expand_vars(value, page.variables)
                m = re.search(r'(?:^|[\s/])(\d{3}|bold|normal)(?=[\s/])', shorthand)
                size = re.search(r'[\d.]+(?:px|rem|em|pt|%)', shorthand)
                if size:
                    tail = shorthand[size.end():].lstrip('/ ')
                    tail = re.sub(r'^[\d.]+\s*', '', tail)
                    add_family_stack = [f.strip().strip('"\'')
                                        for f in split_top(tail) if f.strip()]
                    for part in parts:
                        add_family(part, add_family_stack)
                if m:
                    weight = _numeric_weight(m.group(1))
                    if weight is not None:
                        for part in parts:
                            weight_uses.append((part, weight, offset))

    # inline style="" attributes: each one is its own scope
    for m in re.finditer(r'style\s*=\s*("[^"]*"|\'[^\']*\')', page.markup, re.I):
        body = m.group(1)[1:-1]
        sel = f'[inline style @{page.line(m.start())}]'
        for prop, value, offset in decls(body, m.start(1)):
            if prop == 'font-family':
                add_family(sel, font_stack(value, page.variables))
            elif prop == 'font-weight':
                weight = _numeric_weight(value)
                if weight is not None:
                    weight_uses.append((sel, weight, offset))

    # SVG presentation attributes on a single tag
    for m in re.finditer(r'<[a-zA-Z][^>]*\bfont-weight\s*=\s*["\']([^"\']+)["\'][^>]*>',
                         page.markup):
        weight = _numeric_weight(m.group(1))
        if weight is None:
            continue
        sel = f'[svg attr @{page.line(m.start())}]'
        fam = re.search(r'\bfont-family\s*=\s*["\']([^"\']+)["\']', m.group(0))
        if fam:
            add_family(sel, font_stack(fam.group(1), page.variables))
        weight_uses.append((sel, weight, m.start()))

    return families_by_sel, weight_uses


def _default_families(families_by_sel):
    for key in ('body', 'html', ':root', 'html, body', 'body, html', '*'):
        if families_by_sel.get(key):
            return families_by_sel[key]
    for sel, stack in families_by_sel.items():
        if stack and re.match(r'^(html|body)\b', sel):
            return stack
    return []


def _families_for(sel, families_by_sel, default):
    if families_by_sel.get(sel):
        return families_by_sel[sel]
    best, best_len = None, -1
    for other, stack in families_by_sel.items():
        if not stack or other == sel:
            continue
        if sel.startswith(other + ' ') or sel.startswith(other + '>'):
            if len(other) > best_len:
                best, best_len = stack, len(other)
    return best if best else default


def check_font_weights(page, out):
    """4. Every font-weight the CSS uses is a weight the <link> actually loads."""
    loaded = collect_loaded_fonts(page)
    if not loaded:
        if re.search(r'font-weight', page.css, re.I):
            out.append(Finding('WARN', 'font-weights',
                               'no Google Fonts <link> and no @font-face — '
                               'weights cannot be verified'))
        return

    families_by_sel, weight_uses = collect_font_usage(page)
    default = _default_families(families_by_sel)
    lookup = {name.lower(): name for name in loaded}

    problems = {}
    for sel, weight, offset in weight_uses:
        stack = _families_for(sel, families_by_sel, default)
        target = None
        for fam in stack:
            if fam.lower() in GENERIC_FAMILIES:
                break
            if fam.lower() in lookup:
                target = lookup[fam.lower()]
                break
        if target is None:
            continue                      # system font: nothing to verify
        if loaded[target].has(weight):
            continue
        problems.setdefault((target, weight), []).append(
            f'line {page.line(offset)}  {sel[:60]}')

    for (family, weight), sites in sorted(problems.items()):
        entry = loaded[family]
        heaviest = max(entry.weights | {hi for _lo, hi in entry.ranges} | {0})
        if weight >= 600 and heaviest < weight - 50:
            effect = 'browser synthesizes faux bold (smeared, worst on mono)'
        else:
            effect = f'browser substitutes the nearest loaded face, not {weight}'
        detail = [f'link loads: {entry.describe()}  [{", ".join(sorted(entry.sources))}]',
                  effect]
        detail += sites[:5]
        if len(sites) > 5:
            detail.append(f'... and {len(sites) - 5} more')
        out.append(Finding('FAIL', 'font-weights',
                           f"'{family}' uses font-weight {weight}, which is never loaded",
                           detail))


# --- 5. both themes --------------------------------------------------------

COLOR_RE = re.compile(
    r'(#[0-9a-fA-F]{3,8}\b|\b(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch|color|'
    r'color-mix)\s*\(|\b(?:white|black|transparent|currentcolor)\b|gradient\()',
    re.I)


def check_themes(page, out):
    """5. Every color token in :root is redefined in the theme media query."""
    root_tokens, theme_tokens, saw_theme_block = {}, {}, False
    for selector, body, _so, bo, ctx in page.rules:
        in_scheme = any('prefers-color-scheme' in c for c in ctx)
        if in_scheme:
            saw_theme_block = True
        base = re.sub(r':(?:where|is)\(([^)]*)\)', r'\1', selector)
        if not re.search(r'(?<![\w-])(:root|html|body)(?![\w-])', base):
            continue
        for prop, value, offset in decls(body, bo):
            if not prop.startswith('--') or not COLOR_RE.search(value):
                continue
            if in_scheme:
                theme_tokens.setdefault(prop, offset)
            else:
                root_tokens.setdefault(prop, offset)

    if not root_tokens and not theme_tokens:
        return
    if not saw_theme_block:
        out.append(Finding('WARN', 'both-themes',
                           'no prefers-color-scheme block — the page commits to '
                           'one theme only',
                           [f'{len(root_tokens)} color token(s) defined in :root']))
        return

    only_root = sorted(set(root_tokens) - set(theme_tokens))
    only_theme = sorted(set(theme_tokens) - set(root_tokens))
    details = []
    if only_root:
        details.append('only in :root — ' + ', '.join(only_root[:14])
                       + (' ...' if len(only_root) > 14 else ''))
    if only_theme:
        details.append('only in the media query — ' + ', '.join(only_theme[:14])
                       + (' ...' if len(only_theme) > 14 else ''))
    if details:
        out.append(Finding('WARN', 'both-themes',
                           f'{len(only_root) + len(only_theme)} color token(s) '
                           'defined in one theme only', details))


def check_font_fallback(page, out):
    """6. Every font stack ends in a generic family."""
    seen, bad = set(), []
    candidates = []
    for selector, body, _so, bo, _ctx in page.rules:
        if selector.lower().startswith('@font-face'):
            continue
        for prop, value, offset in decls(body, bo):
            if prop == 'font-family' or (prop.startswith('--') and 'font' in prop):
                candidates.append((prop, value, offset))
    for prop, value, offset in candidates:
        if re.match(r'^(inherit|initial|unset|revert|none)\b', value.strip(), re.I):
            continue
        stack = font_stack(value, page.variables)
        if not stack:
            continue
        if len(stack) == 1 and stack[0].lower() in GENERIC_FAMILIES:
            continue
        last = stack[-1].lower().replace('!important', '').strip()
        if last in GENERIC_FAMILIES:
            continue
        key = ', '.join(stack)
        if key in seen:
            continue
        seen.add(key)
        bad.append(f'line {page.line(offset)}  {prop}: {key[:70]}')
    if bad:
        out.append(Finding('WARN', 'font-fallback',
                           f'{len(bad)} font stack(s) do not end in a generic family',
                           bad[:10] + ['append serif / sans-serif / monospace so a '
                                       'blocked CDN still renders']))


def check_markup(page, out):
    """7. <style>/<script> balance, and every referenced ID exists."""
    for tag in ('style', 'script'):
        opens = len(re.findall(r'<%s\b' % tag, page.html, re.I))
        closes = len(re.findall(r'</%s\s*>' % tag, page.html, re.I))
        if opens != closes:
            out.append(Finding('FAIL', 'markup',
                               f'{opens} <{tag}> open tag(s) but {closes} closing tag(s)',
                               ['an unbalanced block swallows the rest of the page']))

    ids = set(re.findall(r'\bid\s*=\s*["\']([^"\']+)["\']', page.html))
    ids |= set(re.findall(r'\.id\s*=\s*["\'`]([^"\'`]+)["\'`]', page.html))
    ids |= set(re.findall(
        r'setAttribute\(\s*["\']id["\']\s*,\s*["\'`]([^"\'`]+)["\'`]', page.html))
    ids = {i.strip() for i in ids if '${' not in i}

    missing = []
    ref_res = [
        ('getElementById', re.compile(r'getElementById\(\s*["\'`]([^"\'`]+)["\'`]\s*\)')),
        ('querySelector', re.compile(r'querySelector(?:All)?\(\s*["\'`]#([A-Za-z_][\w-]*)')),
    ]
    for label, pattern in ref_res:
        for m in pattern.finditer(page.html):
            name = m.group(1).strip()
            if '${' in name or not name or name in ids:
                continue
            missing.append(f'line {page.line(m.start()):>5}  {label} -> #{name[:50]}')
    if missing:
        out.append(Finding('FAIL', 'markup',
                           f'{len(missing)} ID reference(s) with no matching id= '
                           'in the markup', sorted(set(missing))[:10]))


# --- 8. static page --------------------------------------------------------

ENTRANCE_NAME = re.compile(
    r'fade|slide|reveal|enter|appear|intro|pop|zoom|bounce|rise|drift|float|'
    r'grow|wipe|unfold|stagger|count|type|in$|up$|down$', re.I)
INTERACTIVE = re.compile(
    r':hover|:focus|:active|:checked|:target|:has\(|\[open\]|\[aria-|'
    r'::-webkit-scrollbar|:is\([^)]*hover', re.I)


def check_static(page, out):
    """8. No entrance animation; transitions stay under 0.2s."""
    for selector, body, _so, _bo, _ctx in page.rules:
        if not selector.lower().startswith('@keyframes'):
            continue
        name = selector.split(None, 1)[1].strip() if ' ' in selector else '?'
        opening = re.search(r'(?:from|0%)\s*\{([^{}]*)\}', body, re.I)
        moves = bool(opening and re.search(
            r'opacity\s*:\s*0|transform\s*:|clip-path\s*:|height\s*:\s*0', opening.group(1)))
        if ENTRANCE_NAME.search(name) or moves:
            out.append(Finding('WARN', 'static-page',
                               f'@keyframes {name} looks like an entrance or reveal',
                               ['the kit renders complete and at rest — delete it '
                                'unless the motion carries geometry']))

    for selector, body, _so, bo, ctx in page.rules:
        if selector.startswith('@'):
            continue
        reduced = any('prefers-reduced-motion' in c for c in ctx)
        for prop, value, offset in decls(body, bo):
            if prop in ('animation', 'animation-name') and not reduced:
                if value.strip().lower() in ('none', 'unset', 'initial'):
                    continue
                if INTERACTIVE.search(selector):
                    continue
                out.append(Finding(
                    'WARN', 'static-page',
                    f'animation on a non-interactive selector: {selector[:56]}',
                    [f'line {page.line(offset)}  {prop}: {value[:60]}']))
            elif prop in ('transition', 'transition-duration'):
                slow = []
                for num, unit in re.findall(r'([\d.]+)\s*(ms|s)\b', value):
                    try:
                        seconds = float(num) / (1000 if unit == 'ms' else 1)
                    except ValueError:
                        continue
                    if seconds > 0.2:
                        slow.append(f'{num}{unit}')
                if slow:
                    out.append(Finding(
                        'WARN', 'static-page',
                        f'transition longer than 0.2s on {selector[:52]}',
                        [f'line {page.line(offset)}  {prop}: {value[:60]} '
                         f'({", ".join(slow)})']))


def check_overflow(page, out):
    """9. Grid/flex pages need min-width: 0 or overflow-wrap: break-word."""
    css = page.css
    if not re.search(r'display\s*:\s*(inline-)?(grid|flex)|grid-template', css, re.I):
        return
    has_min = re.search(r'min-width\s*:\s*0', css, re.I)
    has_wrap = re.search(r'overflow-wrap\s*:\s*break-word|word-break\s*:\s*break-word',
                         css, re.I)
    if not has_min and not has_wrap:
        out.append(Finding('WARN', 'overflow',
                           'grid/flex layout with neither min-width: 0 nor '
                           'overflow-wrap: break-word',
                           ['one long token or code span will blow the column out',
                            'see "Overflow Protection" in references/css-patterns.md']))


def check_stamp(page, out):
    """10. The machine-readable provenance comment."""
    if not re.search(r'<!--\s*hc-stamp', page.html, re.I):
        out.append(Finding('WARN', 'hc-stamp',
                           'no <!-- hc-stamp: ... --> comment',
                           ['the Think step\'s variety grep and fact-check both '
                            'read this stamp']))


CHECKS = [
    ('favicon', check_favicon),
    ('head', check_head),
    ('self-contained', check_self_contained),
    ('font-weights', check_font_weights),
    ('both-themes', check_themes),
    ('font-fallback', check_font_fallback),
    ('markup', check_markup),
    ('static-page', check_static),
    ('overflow', check_overflow),
    ('hc-stamp', check_stamp),
]

# ---------------------------------------------------------------- reporting


def check_file(path, quiet):
    """Run every check against one file. Returns (fails, warns, passes)."""
    print(f'\n  {os.path.basename(path)}')
    try:
        with open(path, encoding='utf-8', errors='replace') as fh:
            html = fh.read()
    except OSError as exc:
        print(f'    FAIL  file          cannot read: {exc}')
        return 1, 0, 0

    try:
        page = Page(path, html)
    except Exception as exc:
        print(f'    FAIL  parse         {exc.__class__.__name__}: {exc}')
        return 1, 0, 0

    fails = warns = passes = 0
    if not page.css.strip():
        warns += 1
        if not quiet:
            print('    WARN  parse          no <style> block — the CSS checks '
                  'have nothing to read')

    for name, fn in CHECKS:
        found = []
        try:
            fn(page, found)
        except Exception as exc:
            found.append(Finding('WARN', name,
                                 f'check could not run: {exc.__class__.__name__}: {exc}'))
        if not found:
            passes += 1
            if not quiet:
                print(f'    PASS  {name}')
            continue
        for finding in found:
            if finding.level == 'FAIL':
                fails += 1
            else:
                warns += 1
            if quiet and finding.level != 'FAIL':
                continue
            print(f'    {finding.level:4}  {finding.check:15}{finding.message}')
            for detail in finding.details:
                print(f'          {detail}')
    return fails, warns, passes


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('files', nargs='+')
    ap.add_argument('--quiet', action='store_true', help='only show FAIL rows')
    ap.add_argument('--strict', action='store_true', help='exit 1 on WARN too')
    args = ap.parse_args()

    missing = [f for f in args.files if not os.path.exists(f)]
    if missing:
        for f in missing:
            print(f'no such file: {f}', file=sys.stderr)
        return 2

    fails = warns = passes = 0
    for path in args.files:
        f, w, p = check_file(path, args.quiet)
        fails, warns, passes = fails + f, warns + w, passes + p

    scope = (f'{len(args.files)} file(s) · ' if len(args.files) > 1 else '')
    print(f'\n  {scope}{len(CHECKS) * len(args.files)} check(s) · '
          f'{fails} fail · {warns} warn · {passes} pass')
    if fails == 0 and warns == 0:
        print('  clean\n')
    else:
        print('  Fix every FAIL. Keep a WARN only with a deliberate reason — '
              'a geometry-\n  carrying animation, a token that is the same in '
              'both themes on purpose.\n')

    if fails:
        return 1
    return 1 if (args.strict and warns) else 0


if __name__ == '__main__':
    sys.exit(main())
