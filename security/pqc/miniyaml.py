"""Tiny YAML-subset loader (stdlib only) so the probe runs on any runner without PyYAML.
Supports: block maps, block lists (incl. '- key: v' maps), inline [a, b] lists, {} / [], quoted and plain scalars,
true/false/null, ints, comments. No anchors, multi-line scalars or flow maps. Uses PyYAML when available."""
import re

_KEY = re.compile(r'^([A-Za-z0-9_.\-/]+|"[^"]*"|\'[^\']*\'):(?:\s+(.*))?$')


def _strip_comment(s):
    out, q = [], None
    for i, ch in enumerate(s):
        if q:
            if ch == q:
                q = None
        elif ch in "\"'":
            q = ch
        elif ch == "#" and (i == 0 or s[i - 1] in " \t"):
            break
        out.append(ch)
    return "".join(out).rstrip()


def _scalar(v):
    v = v.strip()
    if v == "" or v in ("null", "~", "Null", "NULL"):
        return None
    if v[0] in "\"'" and v[-1] == v[0] and len(v) >= 2:
        return v[1:-1]
    if v == "[]":
        return []
    if v == "{}":
        return {}
    if v[0] == "[" and v[-1] == "]":
        inner = v[1:-1].strip()
        return [] if not inner else [_scalar(x) for x in _split_flow(inner)]
    if v in ("true", "True", "TRUE"):
        return True
    if v in ("false", "False", "FALSE"):
        return False
    if re.fullmatch(r"-?\d+", v):
        return int(v)
    return v


def _split_flow(s):
    parts, cur, q = [], [], None
    for ch in s:
        if q:
            cur.append(ch)
            if ch == q:
                q = None
        elif ch in "\"'":
            q = ch
            cur.append(ch)
        elif ch == ",":
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    parts.append("".join(cur))
    return parts


def _parse_block(lines, i, indent):
    if lines[i][1].startswith("- ") or lines[i][1] == "-":
        return _parse_list(lines, i, indent)
    return _parse_map(lines, i, indent)


def _parse_list(lines, i, indent):
    out = []
    while i < len(lines) and lines[i][0] == indent and (lines[i][1].startswith("- ") or lines[i][1] == "-"):
        rest = lines[i][1][1:].strip()
        if rest == "":
            if i + 1 < len(lines) and lines[i + 1][0] > indent:
                val, i = _parse_block(lines, i + 1, lines[i + 1][0])
            else:
                val, i = None, i + 1
            out.append(val)
        elif _KEY.match(rest) and not rest.startswith(("'", '"')) or _KEY.match(rest):
            lines[i] = (indent + 2, rest)
            val, i = _parse_map(lines, i, indent + 2)
            out.append(val)
        else:
            out.append(_scalar(rest))
            i += 1
    return out, i


def _parse_map(lines, i, indent):
    out = {}
    while i < len(lines) and lines[i][0] == indent and not lines[i][1].startswith("- "):
        m = _KEY.match(lines[i][1])
        if not m:
            raise ValueError("bad YAML line: %r" % lines[i][1])
        key = _scalar(m.group(1)) if m.group(1)[0] in "\"'" else m.group(1)
        val = m.group(2)
        if val is None or val == "":
            nxt = lines[i + 1] if i + 1 < len(lines) else None
            if nxt and (nxt[0] > indent or (nxt[0] == indent and nxt[1].startswith("- "))):
                out[key], i = _parse_block(lines, i + 1, nxt[0])
            else:
                out[key], i = None, i + 1
        else:
            out[key] = _scalar(val)
            i += 1
    return out, i


def loads(text):
    try:
        import yaml  # type: ignore
        return yaml.safe_load(text)
    except ImportError:
        pass
    return loads_mini(text)


def loads_mini(text):
    lines = []
    for raw in text.splitlines():
        s = _strip_comment(raw.replace("\t", "  "))
        if s.strip() and s.strip() != "---":
            lines.append((len(s) - len(s.lstrip(" ")), s.strip()))
    if not lines:
        return None
    val, i = _parse_block(lines, 0, lines[0][0])
    if i != len(lines):
        raise ValueError("unparsed YAML near: %r" % lines[i][1])
    return val


def load(path):
    with open(path, encoding="utf-8") as fh:
        return loads(fh.read())
