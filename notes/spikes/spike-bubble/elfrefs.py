"""Reference analysis for x86-64 ELF shared objects.

Finds every place that refers to an address inside the loaded image:
  * dynamic relocations: R_X86_64_RELATIVE addends (.rela.dyn) and DT_RELR packed relocs
    (whose implicit addend is the 8-byte value stored at the relocated location)
  * code: RIP-relative disp32 operands in executable sections (brute-force candidate scan,
    each candidate verified by decoding the instruction with capstone)
"""
import struct
import numpy as np
from elftools.elf.elffile import ELFFile
import capstone
from capstone import x86_const

R_X86_64_RELATIVE = 8
R_X86_64_64 = 1


class Elf:
    def __init__(self, data: bytes):
        import io
        self.data = data
        self.elf = ELFFile(io.BytesIO(data))
        assert self.elf["e_machine"] == "EM_X86_64", self.elf["e_machine"]
        self.loads = [(s["p_vaddr"], s["p_offset"], s["p_filesz"], s["p_memsz"], s["p_flags"])
                      for s in self.elf.iter_segments() if s["p_type"] == "PT_LOAD"]
        self.sections = []
        for s in self.elf.iter_sections():
            self.sections.append(dict(name=s.name, addr=s["sh_addr"], off=s["sh_offset"], size=s["sh_size"],
                                      flags=s["sh_flags"], type=s["sh_type"]))
        self._relocs = None
        self._md = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_64)
        self._md.detail = True

    def off2addr(self, off):
        for va, fo, fs, ms, fl in self.loads:
            if fo <= off < fo + fs:
                return va + off - fo
        return None

    def addr2off(self, a):
        for va, fo, fs, ms, fl in self.loads:
            if va <= a < va + fs:
                return fo + a - va
        return None

    def section_of_off(self, off):
        for s in self.sections:
            if s["flags"] & 2 and s["type"] != "SHT_NOBITS" and s["off"] <= off < s["off"] + s["size"]:
                return s["name"]
        return None

    # ---------------------------------------------------------------- relocations
    def relocs(self):
        """list of (r_offset_addr, target_addr, kind) where *(r_offset) holds a pointer to target"""
        if self._relocs is not None:
            return self._relocs
        out = []
        symtab = None
        for s in self.elf.iter_sections():
            if s["sh_type"] == "SHT_RELA" and s["sh_flags"] & 2:
                raw = self.data[s["sh_offset"]:s["sh_offset"] + s["sh_size"]]
                arr = np.frombuffer(raw, dtype=[("off", "<u8"), ("info", "<u8"), ("add", "<i8")])
                typ = arr["info"] & 0xffffffff
                m = typ == R_X86_64_RELATIVE
                for o, a in zip(arr["off"][m], arr["add"][m]):
                    out.append((int(o), int(a), "rela_relative", s.name))
                m64 = typ == R_X86_64_64
                if m64.any():
                    symtab = self.elf.get_section(s["sh_link"])
                    for o, info, a in zip(arr["off"][m64], arr["info"][m64], arr["add"][m64]):
                        sym = symtab.get_symbol(int(info) >> 32)
                        if sym["st_shndx"] != "SHN_UNDEF":
                            out.append((int(o), int(sym["st_value"]) + int(a), "rela_64", s.name))
            elif s["sh_type"] in ("SHT_RELR", 19) or s.name == ".relr.dyn":
                raw = self.data[s["sh_offset"]:s["sh_offset"] + s["sh_size"]]
                words = struct.unpack("<%dQ" % (len(raw) // 8), raw)
                where = 0
                for w in words:
                    if w & 1 == 0:
                        self._relr_add(out, w); where = w + 8
                    else:
                        b = w >> 1; i = 0
                        while b:
                            if b & 1:
                                self._relr_add(out, where + i * 8)
                            b >>= 1; i += 1
                        where += 63 * 8
        self._relocs = out
        return out

    def _relr_add(self, out, a):
        off = self.addr2off(a)
        if off is not None:
            out.append((a, struct.unpack_from("<Q", self.data, off)[0], "relr", ".relr.dyn"))

    # ---------------------------------------------------------------- code refs
    def exec_sections(self):
        return [s for s in self.sections if s["flags"] & 4 and s["type"] != "SHT_NOBITS" and s["size"]]

    def code_refs(self, targets):
        """dict target_addr -> list of (disp_file_offset, insn_addr, mnemonic) for RIP-relative refs"""
        targets = np.array(sorted(set(targets)), dtype=np.int64)
        res = {int(t): [] for t in targets}
        if not len(targets):
            return res
        for s in self.exec_sections():
            buf = self.data[s["off"]:s["off"] + s["size"]]
            for k in range(4):
                n = (len(buf) - k) // 4
                if n <= 0:
                    continue
                arr = np.frombuffer(buf, dtype="<i4", count=n, offset=k).astype(np.int64)
                pos = k + 4 * np.arange(n, dtype=np.int64)
                val = arr + s["addr"] + pos + 4  # target if insn ends right after disp32
                hit = np.nonzero(np.isin(val, targets))[0]
                for h in hit:
                    p = int(pos[h]); t = int(val[h])
                    v = self._verify(buf, s["addr"], p, t)
                    if v:
                        res[t].append((s["off"] + p, v[0], v[1]))
        return res

    def _verify(self, buf, base, p, t):
        for back in range(1, 12):
            st = p - back
            if st < 0:
                break
            try:
                insn = next(self._md.disasm(buf[st:st + 16], base + st, 1))
            except StopIteration:
                continue
            if insn.disp_offset == back and insn.disp_size == 4:
                for op in insn.operands:
                    if op.type == x86_const.X86_OP_MEM and op.mem.base == x86_const.X86_REG_RIP \
                            and insn.address + insn.size + op.mem.disp == t:
                        return (insn.address, insn.mnemonic)
        return None

    # ---------------------------------------------------------------- free space
    def free_ranges(self, min_len=8):
        """file ranges inside a read-only (non-exec, non-writable) PT_LOAD file image not covered by
        any allocated section: never referenced by anything, safe to place new strings in."""
        out = []
        for va, fo, fs, ms, fl in self.loads:
            if fl & 1 or fl & 2:  # PF_X / PF_W
                continue
            covered = sorted((s["off"], s["off"] + s["size"]) for s in self.sections
                             if s["flags"] & 2 and s["type"] != "SHT_NOBITS" and s["size"])
            cur = fo
            if fo == 0:
                h = self.elf.header
                cur = max(h["e_ehsize"], h["e_phoff"] + h["e_phnum"] * h["e_phentsize"])
            # include ELF/program headers at segment start as covered
            for a, b in covered + [(fo + fs, fo + fs)]:
                if a > cur and a <= fo + fs and cur >= fo:
                    if a - cur >= min_len:
                        out.append((cur, a))
                cur = max(cur, b)
        return out
