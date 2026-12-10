"""Patch module-name strings inside Cython >= 3.1 LZSS-compressed string tables, in place.

Cython 3.1+ stores all string constants of a module as ONE compressed blob
(Cython/Compiler/Code.py, default algorithm 90 = 'lzss'); the decoder
(__pyx_lzss_decompress in Cython/Utility/StringTools.c) requires the exact
compressed length, so we cannot re-encode with a different size.
Strategy: locate the blob, decode while tracking each output byte's provenance
(literal at compressed offset i, or a copy of an earlier output byte), and
change only literal bytes so that every 'numpy' occurrence in the DECODED text
becomes the new name. Fails (reports conflicts) when a literal is shared by
an occurrence and a non-occurrence with different desired values.
"""
import re, sys

PROTECT = {}  # name -> list of identifiers (bytes) that contain the name but are NOT the module

def protected_spans(text, mapping):
    spans = set()
    for k in mapping:
        for ident in PROTECT.get(k, ()):
            for m in re.finditer(re.escape(ident), text):
                off = ident.find(k.encode())
                while off >= 0:
                    spans.add(m.start() + off); off = ident.find(k.encode(), off + 1)
    return spans

def table_sub(text, mapping):
    """Rename occurrences inside a separator-less Cython string table."""
    words = b"|".join(re.escape(k.encode()) for k in mapping)
    occ = re.compile(rb"(?<![.])(" + words + rb")")
    bmap = {k.encode(): v.encode() for k, v in mapping.items()}
    prot = protected_spans(text, mapping)
    n = 0
    def rep(m):
        nonlocal n
        if m.start() in prot and not (m.start() > 0 and text[m.start() - 1:m.start()].isdigit()):
            return m.group(0)
        n += 1
        return bmap[m.group(1)]
    return occ.sub(rep, text), n

def find_length_index(data, U, cache={}):
    """Cython emits `const struct { unsigned int length: N; } str_length_index[]` (and bytes_...):
    an array of u32 string lengths. Find a contiguous u32 run (4-aligned) summing exactly to U."""
    import struct
    import hashlib
    key = hashlib.sha1(data).digest()
    if key not in cache:
        n = len(data) // 4
        cache.clear(); cache[key] = struct.unpack_from(f"<{n}I", data, 0)
    vals = cache[key]
    n = len(vals); i = 0
    best = None
    while i < n:
        if vals[i] >= 65536:
            i += 1; continue
        j = i
        while j < n and vals[j] < 65536:
            j += 1
        if j - i >= 4:
            # two-pointer search for sub-run summing to U
            lo = i; tot = 0
            for hi in range(i, j):
                tot += vals[hi]
                while tot > U and lo <= hi:
                    tot -= vals[lo]; lo += 1
                if tot == U and hi - lo + 1 >= 4:
                    cand = list(vals[lo:hi + 1])
                    if best is None or len(cand) > len(best):
                        best = cand
        i = j + 1
    return best

STR_RE_CACHE = {}
def string_sub(t, mapping):
    """Rename inside ONE string constant: identifier-bounded or Cython length-mangled."""
    key = tuple(sorted(mapping.items()))
    if key not in STR_RE_CACHE:
        words = b"|".join(re.escape(k.encode()) for k in mapping)
        STR_RE_CACHE[key] = (re.compile(rb"(?:(?<![\w.])|(?<=[0-9]))(" + words + rb")(?:(?!\w)|(?=_))"),
                             {k.encode(): v.encode() for k, v in mapping.items()})
    rx, bmap = STR_RE_CACHE[key]
    return rx.subn(lambda m: bmap[m.group(1)], t)

def plausible_segmentation(text, lens):
    if not lens or len(lens) < 10:
        return False
    pos = 0; ident = 0
    for l in lens:
        if re.fullmatch(rb"[A-Za-z_][\w.]*", text[pos:pos + l]):
            ident += 1
        pos += l
    return ident / len(lens) >= 0.4

def table_sub_auto(text, mapping, data):
    lens = find_length_index(data, len(text))
    if not plausible_segmentation(text, lens):
        lens = None
    if lens is None:
        r, n = table_sub(text, mapping)
        if EXTRA is not None:
            r, n2 = EXTRA(r); n += n2
        return r, n, "heuristic"
    out = []; pos = 0; total = 0
    for l in lens:
        r, n = string_sub(text[pos:pos + l], mapping); out.append(r); total += n; pos += l
    r = b"".join(out)
    if EXTRA is not None:  # exact module qualnames, whatever precedes them (index may be spurious)
        r, n2 = EXTRA(r); total += n2
    return r, total, f"segmented({len(lens)})"

EXTRA = None  # set by shade2: renames exact dotted qualnames of real modules

def decode(src, start, max_out=2_000_000):
    """Return (out bytearray, prov list(root literal idx per out byte), end positions list[(out_len, src_pos)])."""
    out = bytearray(); root = []; bounds = []
    pos = start; n = len(src)
    try:
        while True:
            flags = src[pos] | 0xFF00; pos += 1
            while flags & 0x100:
                if flags & 1:
                    out.append(src[pos]); root.append(pos); pos += 1
                else:
                    lo = src[pos]; hi = src[pos + 1]; pos += 2
                    if not lo & 0x80:
                        off = lo; ln = hi
                    elif not hi & 0x80:
                        off = 0x80 + (((hi << 2) & 0x180) | (lo & 0x7F)); ln = hi & 0x1F
                    else:
                        off = 0x80 + ((hi & 0x7F) << 7 | (lo & 0x7F)); ln = src[pos]; pos += 1
                    ln += 3
                    ref = len(out) - off - ln
                    if ref < 0:
                        return out, root, bounds, "badref"
                    for k in range(ln):
                        out.append(out[ref + k]); root.append(root[ref + k])
                bounds.append((len(out), pos))
                if len(out) >= max_out or pos >= n:
                    return out, root, bounds, "limit"
                flags >>= 1
    except IndexError:
        return out, root, bounds, "eof"

def printable_ratio(b):
    if not b: return 0
    return sum(c >= 32 or c in (9, 10, 13) for c in b) / len(b)

_FIRST = bytes(c for c in range(256) if c & 7 == 7)  # first 3 tokens must be literals
_CAND = re.compile(b"(?=[" + re.escape(_FIRST) + rb"][\x00\x09\x0a\x20-\x7e]{3})")

def find_blobs(data, min_len=500):
    """Brute-force scan for positions that decode to a long, text-like stream."""
    cands = []
    skip_until = -1
    for m in _CAND.finditer(data):
        s = m.start()
        if s < skip_until:
            continue
        out, root, bounds, why = decode(data, s, max_out=1024)
        if len(out) < 1024 or printable_ratio(out) < 0.97:
            continue
        out, root, bounds, why = decode(data, s, max_out=2_000_000)
        last_ok = 0
        for i in range(0, len(out), 256):
            if printable_ratio(out[i:i + 256]) > 0.9:
                last_ok = min(len(out), i + 256)
            else:
                break
        if last_ok >= min_len:
            cands.append((s, last_ok))
    return cands

def patch(data, mapping, verbose=True):
    data = bytearray(data)
    words = b"|".join(re.escape(k.encode()) for k in mapping)
    occ_re = re.compile(rb"(?<![A-Za-z_])(" + words + rb")(?:(?![A-Za-z0-9_])|(?=_[0-9]))")
    bmap = {k.encode(): v.encode() for k, v in mapping.items()}
    report = []
    used = set()
    for s, valid_len in find_blobs(bytes(data)):
        if s in used:
            continue
        out, root, bounds, why = decode(bytes(data), s, max_out=valid_len)
        out = out[:valid_len]; root = root[:valid_len]
        desired = {}  # literal src idx -> set of desired byte values
        for i, c in enumerate(out):
            desired.setdefault(root[i], set())
        # default: every output byte wants to keep its value
        want = bytearray(out)
        nocc = 0
        for m in occ_re.finditer(out):
            nocc += 1
            new = bmap[m.group(1)]
            want[m.start(1):m.end(1)] = new
        for i in range(len(out)):
            desired[root[i]].add(want[i])
        conflicts = [k for k, v in desired.items() if len(v) > 1]
        changed = 0
        if not conflicts:
            for k, v in desired.items():
                (val,) = v
                if data[k] != val:
                    data[k] = val; changed += 1
        used.add(s)
        report.append(dict(start=s, decoded=len(out), occurrences=nocc, conflicts=len(conflicts), literals_changed=changed))
    return bytes(data), report

if __name__ == "__main__":
    path, *maps = sys.argv[1:]
    mapping = dict(m.split("=") for m in maps)
    new, rep = patch(open(path, "rb").read(), mapping)
    print(path, rep)


# ---------------------------------------------------------------------------
# Exact-size re-encoding (handles the concatenated string table, where names
# have no separators, and literal/back-reference sharing conflicts).
# ---------------------------------------------------------------------------
W2 = 0x80 + 512
W3 = 0x80 + 16384

def ref_size(out_pos, src, ln):
    off = out_pos - src - ln
    if off < 0 or ln < 3 or ln > 258:
        return None
    if off <= 0x7F:
        return 2
    if off - 0x80 < 512 and ln - 3 < 32:
        return 2
    if off - 0x80 < 16384 and ln > 3:
        return 3
    return None

def tokenize(stream, ulen):
    toks = []; out = bytearray(); pos = 0
    while True:
        flags = stream[pos] | 0xFF00; pos += 1
        while flags & 0x100:
            if flags & 1:
                toks.append(("L", stream[pos])); out.append(stream[pos]); pos += 1
            else:
                lo = stream[pos]; hi = stream[pos + 1]; pos += 2
                if not lo & 0x80: off = lo; ln = hi
                elif not hi & 0x80: off = 0x80 + (((hi << 2) & 0x180) | (lo & 0x7F)); ln = hi & 0x1F
                else: off = 0x80 + ((hi & 0x7F) << 7 | (lo & 0x7F)); ln = stream[pos]; pos += 1
                ln += 3; src = len(out) - off - ln
                toks.append(("R", src, ln)); out += out[src:src + ln]
            if len(out) >= ulen:
                return toks, pos
            flags >>= 1

def serialize(toks):
    res = bytearray(); out_pos = 0
    for g in range(0, len(toks), 8):
        grp = toks[g:g + 8]; fpos = len(res); res.append(0); flags = 0
        for i, t in enumerate(grp):
            if t[0] == "L":
                flags |= 1 << i; res.append(t[1]); out_pos += 1
            else:
                _, src, ln = t; off = out_pos - src - ln; lb = ln - 3
                if off <= 0x7F:
                    res += bytes([off, lb])
                elif off - 0x80 < 512 and lb < 32:
                    o = off - 0x80; res += bytes([(o & 0x7F) | 0x80, ((o & 0x180) >> 2) | lb])
                else:
                    o = off - 0x80; assert o < 16384 and lb <= 255, (off, ln)
                    res += bytes([(o & 0x7F) | 0x80, ((o >> 7) & 0x7F) | 0x80, lb])
                out_pos += ln
        res[fpos] = flags
    return bytes(res)

def positions(toks):
    p = 0; ps = []
    for t in toks:
        ps.append(p); p += 1 if t[0] == "L" else t[2]
    return ps

def fit(toks, text, target, max_iter=10000):
    """Adjust a valid token list so the serialized size == target exactly."""
    for _ in range(max_iter):
        size = len(serialize(toks))
        if size == target:
            return toks
        ps = positions(toks)
        changed = False
        if size < target:  # grow: peel first byte of a long ref into a literal
            for i in range(len(toks) - 1, -1, -1):
                t = toks[i]
                if t[0] == "R" and t[2] >= 4 and ref_size(ps[i] + 1, t[1] + 1, t[2] - 1):
                    toks = toks[:i] + [("L", text[ps[i]]), ("R", t[1] + 1, t[2] - 1)] + toks[i + 1:]
                    changed = True; break
            if not changed:  # turn a 3-long ref into literals
                for i in range(len(toks) - 1, -1, -1):
                    t = toks[i]
                    if t[0] == "R":
                        toks = toks[:i] + [("L", text[ps[i] + k]) for k in range(t[2])] + toks[i + 1:]
                        changed = True; break
        else:  # shrink: replace a run of >=3 literals by a back reference
            for i in range(len(toks) - 3):
                if all(toks[i + k][0] == "L" for k in range(3)):
                    p = ps[i]; run = 3
                    while i + run < len(toks) and toks[i + run][0] == "L" and run < 258:
                        run += 1
                    for ln in range(run, 2, -1):
                        lo = max(0, p - W3)
                        src = text.rfind(text[p:p + ln], lo, p)
                        if src >= 0 and src + ln <= p and ref_size(p, src, ln):
                            new = toks[:i] + [("R", src, ln)] + toks[i + ln:]
                            if len(serialize(new)) < size:
                                toks = new; changed = True; break
                    if changed:
                        break
        if not changed:
            raise RuntimeError(f"cannot fit: size {size} target {target}")
    raise RuntimeError("fit did not converge")

def code_immediates(data):
    """Integer immediates in machine code (arm64 MOVZ/MOVK/MOVN, x86-64 mov r32/r64, imm32).
    The decompress call passes the uncompressed length as a literal, so the true table
    length must appear here; this disambiguates the many prefixes that also verify."""
    import struct
    vals = set()
    n = len(data) // 4
    ws = struct.unpack_from(f"<{n}I", data, 0)
    for i, w in enumerate(ws):
        if (w & 0x7F800000) == 0x52800000:
            rd = w & 31; imm = ((w >> 5) & 0xFFFF) << (16 * ((w >> 21) & 3)); vals.add(imm)
            for j in range(i + 1, min(i + 6, n)):
                w2 = ws[j]
                if (w2 & 0x7F800000) == 0x72800000 and (w2 & 31) == rd:
                    imm |= ((w2 >> 5) & 0xFFFF) << (16 * ((w2 >> 21) & 3)); vals.add(imm)
    for m in re.finditer(rb"(?:[\xb8-\xbf]|\x48\xc7[\xc0-\xc7]|\x49\xc7[\xc0-\xc7])(....)", data, re.S):
        vals.add(struct.unpack("<I", m.group(1))[0])
    return vals

def find_exact_blobs(data, max_out=3_000_000):
    """Yield (start, ulen, clen): a stream start found by find_blobs, an end where
    (a) the next byte is the C-literal NUL, (b) ulen is a code immediate,
    (c) ulen - clen >= 200 (Cython only compresses when that saves > 200 bytes),
    (d) Cython's own compressor reproduces data[start:start+clen] bit-exactly (if importable)."""
    try:
        from Cython.LZSS import lzss_compress
    except ImportError:
        lzss_compress = None
    imms = code_immediates(data)
    covered_until = -1
    for s, vl in find_blobs(data):
        if s < covered_until:
            continue
        out, root, bounds, why = decode(data, s, max_out=max_out)
        hits = [(ol, p) for ol, p in bounds if ol >= vl // 2 and p < len(data) and data[p] == 0
                and (ol in imms or ol - 1 in imms) and ol - (p - s) >= 200]
        verified = [(ol, p) for ol, p in reversed(hits)
                    if lzss_compress is None or lzss_compress(bytes(out[:ol])) == data[s:p]]
        if not verified:
            continue
        # prefer an end confirmed by Cython's string-length index (sum of lengths == U);
        # otherwise the verified end closest to where the decoded text stops looking like text
        conf = [(ol, p) for ol, p in verified
                if plausible_segmentation(bytes(out[:ol]), find_length_index(data, ol))]
        ol, p = conf[0] if conf else min(verified, key=lambda h: abs(h[0] - vl))
        yield s, ol, p - s
        covered_until = p

def patch_exact(data, mapping):
    data = bytearray(data); report = []
    words = b"|".join(re.escape(k.encode()) for k in mapping)
    # no left word-boundary: the table concatenates strings with no separators
    occ = re.compile(rb"(?<![_.])(" + words + rb")")
    bmap = {k.encode(): v.encode() for k, v in mapping.items()}
    for s, U, C in list(find_exact_blobs(bytes(data))):
        toks, end = tokenize(bytes(data[s:s + C]), U)
        assert end == C
        out = bytearray(); [out.extend([t[1]]) if t[0] == "L" else out.extend(out[t[1]:t[1] + t[2]]) for t in toks]
        text = bytes(out)
        new_text, n, how = table_sub_auto(text, mapping, bytes(data))
        if n == 0:
            report.append(dict(start=s, U=U, C=C, subs=0)); continue
        # re-tokenize: same tokens are still valid structurally; re-point literals and
        # fix conflicting refs by recomputing from scratch with a greedy matcher
        try:
            from Cython.LZSS import lzss_compress
            base = lzss_compress(new_text)
            toks2, e2 = tokenize(base, len(new_text))
        except ImportError:
            toks2 = [("L", b) for b in new_text]
        toks2 = fit(toks2, new_text, C)
        blob = serialize(toks2)
        o2, _, b2, _ = decode(blob + b"\0" * 8, 0, max_out=U)
        assert bytes(o2[:U]) == new_text and len(blob) == C
        data[s:s + C] = blob
        report.append(dict(start=s, U=U, C=C, subs=n, how=how))
    return bytes(data), report


# ---------------------------------------------------------------------------
# Cython string tables compressed with zlib (CYTHON_COMPRESS_STRINGS=1, e.g. scipy 1.18 /
# Cython 3.2). Decompressed via Python's zlib.decompress(blob[:clen]), which ignores bytes
# after the end of the deflate stream, so a SHORTER re-compression padded with NULs works.
# ---------------------------------------------------------------------------
def patch_zlib(data, mapping):
    import zlib
    data = bytearray(data); report = []
    words = b"|".join(re.escape(k.encode()) for k in mapping)
    occ = re.compile(rb"(?<![_.])(" + words + rb")")
    bmap = {k.encode(): v.encode() for k, v in mapping.items()}
    for m in re.finditer(rb"\x78[\x01\x5e\x9c\xda]", bytes(data)):
        s = m.start()
        d = zlib.decompressobj()
        try:
            text = d.decompress(bytes(data[s:s + 4_000_000]))
        except zlib.error:
            continue
        if not d.eof or len(text) < 200:
            continue
        clen = len(data[s:s + 4_000_000]) - len(d.unused_data)
        new_text, nsub, how = table_sub_auto(text, mapping, bytes(data))
        if not nsub:
            report.append(dict(start=s, U=len(text), C=clen, subs=0)); continue
        best = None
        for lvl in range(9, 0, -1):
            for strat in (zlib.Z_DEFAULT_STRATEGY, zlib.Z_FILTERED):
                c = zlib.compressobj(lvl, zlib.DEFLATED, 15, 9, strat)
                blob = c.compress(new_text) + c.flush()
                if len(blob) <= clen and (best is None or len(blob) < len(best)):
                    best = blob
        if best is None:
            try:
                import zopfli.zlib
                for it in (15, 50, 200):
                    blob = zopfli.zlib.compress(new_text, numiterations=it)
                    if len(blob) <= clen:
                        best = blob; break
            except ImportError:
                pass
        if best is None:
            report.append(dict(start=s, U=len(text), C=clen, subs=-1, error="recompressed larger")); continue
        assert zlib.decompress(best + b"\0" * (clen - len(best))) == new_text
        data[s:s + clen] = best + b"\0" * (clen - len(best))
        report.append(dict(start=s, U=len(text), C=clen, subs=nsub, newC=len(best), how=how))
    return bytes(data), report
