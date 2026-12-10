"""Reference-aware renaming of plain C strings in x86-64 ELF shared objects.

For every occurrence of a mapped name in loaded string data, find every reference (relocation
addends, RELR slots, RIP-relative code operands) that points into the containing string, and
decide per reference whether the string *as seen from that reference* names the module:
  rename  <=> (prefix empty, or ends in a non-identifier char other than '.') and suffix is not
              an identifier char                       e.g. "numpy", "numpy._core", "init numpy"
           or Cython length-mangling  "...5numpy_..." (prefix ends in a digit, suffix '_')
If all references agree, patch in place (same length). If they disagree (GNU ld tail merging:
"to_numpy\\0" also serves as "numpy\\0"), leave the bytes alone and give the references that want
the rename their own renamed copy of the string, appended after the end of a read-only PT_LOAD
segment (whose p_filesz/p_memsz grow to cover it), redirecting disp32 / addends / RELR slots.
"""
import os, re, struct
from elfrefs import Elf

IDENT = set(b"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")
DIGITS = set(b"0123456789")
STRING_SECTIONS = (".rodata", ".data.rel.ro", ".data")


def want(prefix: bytes, suffix_byte: int) -> bool:
    if prefix and prefix[-1] in DIGITS and suffix_byte == ord("_"):
        return True  # Cython mangling __pyx_t_5numpy_int32_t (renamed in compressed tables too)
    if prefix and (prefix[-1] in IDENT or prefix[-1] == ord(".")):
        return False
    return suffix_byte not in IDENT


def patch(data: bytes, mapping: dict, skip_ranges=(), report=None):
    e = Elf(data)
    bmap = {k.encode(): v.encode() for k, v in mapping.items()}
    rx = re.compile(b"|".join(re.escape(k) for k in sorted(bmap, key=len, reverse=True)))
    occ = []
    for m in rx.finditer(data):
        o = m.start()
        if any(a <= o < b for a, b in skip_ranges):
            continue
        if e.section_of_off(o) not in STRING_SECTIONS:
            continue
        occ.append((o, m.group()))
    rep = report if report is not None else {}
    rep.setdefault("inplace", 0); rep.setdefault("kept", 0); rep.setdefault("redirected", 0)
    rep.setdefault("unreferenced_renamed", 0); rep.setdefault("redirect_failed", [])
    if not occ:
        return data, rep
    out = bytearray(data)
    # string extents
    ext = {}
    targets = set()
    for o, n in occ:
        s = o
        while s > 0 and data[s - 1] != 0 and o - s < 4096:
            s -= 1
        end = data.find(b"\0", o)
        ext[o] = (s, end)
        for off in range(s, o + len(n)):
            a = e.off2addr(off)
            if a is not None:
                targets.add(a)
    reloc_by_target = {}
    rela_sections = {s.name: s for s in e.elf.iter_sections() if s["sh_type"] == "SHT_RELA"}
    # locate rela entries by scanning raw tables again (need entry file offsets)
    import numpy as np
    for name, s in rela_sections.items():
        if not s["sh_flags"] & 2:
            continue
        raw = data[s["sh_offset"]:s["sh_offset"] + s["sh_size"]]
        arr = np.frombuffer(raw, dtype=[("off", "<u8"), ("info", "<u8"), ("add", "<i8")])
        typ = arr["info"] & 0xffffffff
        for idx in np.nonzero((typ == 8) & np.isin(arr["add"], np.array(sorted(targets), dtype=np.int64)))[0]:
            t = int(arr["add"][idx])
            reloc_by_target.setdefault(t, []).append(("rela", s["sh_offset"] + 24 * int(idx) + 16, int(arr["off"][idx])))
    for (where, tgt, kind, sec) in e.relocs():
        if kind == "relr" and tgt in targets:
            reloc_by_target.setdefault(tgt, []).append(("relr", e.addr2off(where), where))
    crefs = e.code_refs(targets)
    # Cython >= 3.1 keeps all string constants of a module in ONE concatenated table without
    # separators (compressed or not). Its length index is built from code immediates, so the
    # segmentation is unknown: rename inside it with the identifier heuristic (lzss_patch.table_sub,
    # which protects identifiers like to_numpy found in the package sources).
    cy31 = b"_cython_3_" in data and not re.search(rb"_cython_3_0_", data)
    tables = set()
    if cy31:
        import lzss_patch
        for o, n in occ:
            s, end = ext[o]
            if end - s >= 128 and (s, end) not in tables:
                tables.add((s, end))
                region = bytes(out[s:end])
                new_region, k = lzss_patch.table_sub(region, mapping)
                out[s:end] = new_region
                rep["table_subs"] = rep.get("table_subs", 0) + k
    new_strings = []  # (bytes, [patch sites], delta-from-old-target)
    for o, n in occ:
        s, end = ext[o]
        if (s, end) in tables:
            continue
        newname = bmap[n]
        if len(newname) != len(n):
            raise ValueError("same-length names required")
        suffix_byte = data[o + len(n)]
        refs = []  # (k, kind, site)
        for off in range(s, o + len(n)):
            a = e.off2addr(off)
            for r in reloc_by_target.get(a, []):
                refs.append((off - o, r))
            for c in crefs.get(a, []):
                refs.append((off - o, ("code", c[0], c[1])))
        if not refs:
            if want(data[s:o], suffix_byte):
                out[o:o + len(n)] = newname; rep["unreferenced_renamed"] += 1
            continue
        wants = {}
        for k, r in refs:
            wants.setdefault(k, want(data[o + k:o], suffix_byte) if k <= 0 else False)
        if all(wants.values()):
            out[o:o + len(n)] = newname; rep["inplace"] += 1
        elif not any(wants.values()):
            rep["kept"] += 1
        elif os.environ.get("SHADE_FORCE_INPLACE"):  # deliberately reproduce the old to_numpy bug
            out[o:o + len(n)] = newname; rep["inplace"] += 1
        else:
            # split: give each wanting reference offset its own renamed copy
            for k, w in wants.items():
                if not w:
                    continue
                sites = [r for kk, r in refs if kk == k]
                new_strings.append((bytes(data[o + k:o]) + newname + bytes(data[o + len(n):end + 1]),
                                    sites, e.off2addr(o + k)))
            rep["kept"] += 1
    if new_strings:
        out = _append_and_redirect(e, out, new_strings, rep)
    return bytes(out), rep


def _append_and_redirect(e, out, new_strings, rep):
    h = e.elf.header
    # choose a read-only, non-exec PT_LOAD with zero bytes after its file image up to the next segment
    loads = [(i, s) for i, s in enumerate(e.elf.iter_segments()) if s["p_type"] == "PT_LOAD"]
    need = sum(len(b) for b, _, _ in new_strings)
    for idx, (pi, seg) in enumerate(loads):
        if seg["p_flags"] != 4 or seg["p_filesz"] != seg["p_memsz"]:
            continue
        fend = seg["p_offset"] + seg["p_filesz"]; vend = seg["p_vaddr"] + seg["p_filesz"]
        nxt = loads[idx + 1][1] if idx + 1 < len(loads) else None
        room_f = (nxt["p_offset"] - fend) if nxt else 0
        room_v = (nxt["p_vaddr"] - vend) if nxt else 0
        if min(room_f, room_v) >= need and not any(out[fend:fend + need]):
            break
    else:
        rep["redirect_failed"].append("no room")
        return out
    pos = fend
    for blob, sites, old_addr in new_strings:
        new_addr = vend + (pos - fend)
        out[pos:pos + len(blob)] = blob
        delta = new_addr - old_addr
        for site in sites:
            kind = site[0]
            if kind == "code":
                d, = struct.unpack_from("<i", out, site[1]); struct.pack_into("<i", out, site[1], d + delta)
            elif kind == "rela":
                a, = struct.unpack_from("<q", out, site[1]); struct.pack_into("<q", out, site[1], a + delta)
                loc = e.addr2off(site[2])
                if loc is not None and struct.unpack_from("<q", out, loc)[0] == old_addr:
                    struct.pack_into("<q", out, loc, new_addr)
            elif kind == "relr":
                a, = struct.unpack_from("<q", out, site[1]); struct.pack_into("<q", out, site[1], a + delta)
            rep["redirected"] += 1
        pos += len(blob)
    ph = h["e_phoff"] + pi * h["e_phentsize"]
    struct.pack_into("<QQ", out, ph + 32, seg["p_filesz"] + need, seg["p_memsz"] + need)
    return out
