pip install -q uv >/dev/null 2>&1
uv pip install -q --target /tmp/p pandas==2.1.4 numpy==1.26.4 pyelftools >/dev/null 2>&1
PYTHONPATH=/tmp/p python - <<'PY'
import re, glob
from elftools.elf.elffile import ELFFile
from elftools.elf.relocation import RelocationSection
f = glob.glob('/tmp/p/pandas/_libs/tslibs/timestamps*.so')[0]
d = open(f, 'rb').read()
elf = ELFFile(open(f, 'rb'))
def off2va(off):
    for seg in elf.iter_segments():
        if seg['p_type'] == 'PT_LOAD' and seg['p_offset'] <= off < seg['p_offset'] + seg['p_filesz']:
            return off - seg['p_offset'] + seg['p_vaddr']
targets = {}
for m in re.finditer(rb'numpy', d):
    targets[off2va(m.start())] = d[max(0, m.start()-12):m.end()+1]
hits = {}
for sec in elf.iter_sections():
    if isinstance(sec, RelocationSection):
        for r in sec.iter_relocations():
            a = r['r_addend'] if r.is_RELA() else None
            if a in targets:
                hits[a] = hits.get(a, 0) + 1
for a, n in hits.items():
    print(f"relocation(s) -> {targets[a]!r}: {n}")
PY
