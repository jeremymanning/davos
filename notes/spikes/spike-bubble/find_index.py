import struct, sys
def runs(data, maxv=65536, minlen=3):
    out = []
    for align in range(4):
        n = (len(data) - align) // 4
        vals = struct.unpack_from(f"<{n}I", data, align)
        i = 0
        while i < n:
            if not (0 < vals[i] < maxv):
                i += 1; continue
            j = i
            while j < n and 0 < vals[j] < maxv:   # lengths are >= 1
                j += 1
            if j - i >= minlen:
                out.append((align + 4 * i, list(vals[i:j])))
            i = j + 1
    return out

def find_split(data, U, text=None):
    """str_length_index and bytes_length_index: a run (or sub-run) summing to U, or two runs summing to U"""
    rs = runs(data)
    sums = {}
    cands = []
    for off, v in rs:
        # all prefix-anchored and full sub-runs (index arrays are whole runs normally)
        tot = sum(v)
        sums.setdefault(tot, []).append((off, v))
        if tot == U:
            cands.append([(off, v)])
    for tot, lst in sums.items():
        if tot < U and (U - tot) in sums:
            for a in lst:
                for b in sums[U - tot]:
                    if a[0] != b[0]:
                        cands.append([a, b])
    return cands

if __name__ == "__main__":
    d = open(sys.argv[1], "rb").read()
    U = int(sys.argv[2])
    for c in find_split(d, U)[:5]:
        print([(o, len(v), v[:10]) for o, v in c])
