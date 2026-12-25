"""Small QR code maker (byte mode, level L, versions 1-5) so no package is needed."""
DATA = [19, 34, 55, 80, 108]
ECC = [7, 10, 15, 20, 26]
EXP, LOG = [0] * 255, [0] * 256
_x = 1
for _i in range(255):
    EXP[_i] = _x
    LOG[_x] = _i
    _x <<= 1
    if _x & 256:
        _x ^= 0x11D


def _mul(a, b):
    return EXP[(LOG[a] + LOG[b]) % 255] if a and b else 0


def _error_bytes(data, n):
    gen = [1]
    for i in range(n):
        nxt = gen + [0]
        for j, g in enumerate(gen):
            nxt[j + 1] ^= _mul(g, EXP[i])
        gen = nxt
    rem = list(data) + [0] * n
    for i in range(len(data)):
        f = rem[i]
        for j, g in enumerate(gen):
            rem[i + j] ^= _mul(g, f)
    return rem[len(data):]


def qr_matrix(text):
    raw = text.encode()
    v = next((i for i, cap in enumerate(DATA) if len(raw) + 2 <= cap), None)
    if v is None:
        raise ValueError("Text too long for this QR code")
    bits = "0100" + format(len(raw), "08b") + "".join(format(b, "08b") for b in raw) + "0000"
    data = [int(bits[i:i + 8].ljust(8, "0"), 2) for i in range(0, len(bits), 8)]
    pad = 0
    while len(data) < DATA[v]:
        data.append(0x11 if pad % 2 else 0xEC)
        pad += 1
    bits = "".join(format(b, "08b") for b in data + _error_bytes(data, ECC[v]))

    size = 21 + v * 4
    m = [[None] * size for _ in range(size)]

    def put(r, c, on):
        if 0 <= r < size and 0 <= c < size:
            m[r][c] = 1 if on else 0

    def square(r, c, radius, light):
        for i in range(-radius, radius + 1):
            for j in range(-radius, radius + 1):
                put(r + i, c + j, max(abs(i), abs(j)) not in light)

    square(3, 3, 4, (2, 4))
    square(3, size - 4, 4, (2, 4))
    square(size - 4, 3, 4, (2, 4))
    if v > 0:
        square(size - 7, size - 7, 2, (1,))
    for i in range(8, size - 8):
        put(6, i, i % 2 == 0)
        put(i, 6, i % 2 == 0)

    fmt = 0x77C4  # level L, mask 0
    for i in range(15):
        on = (fmt >> i) & 1
        put(i if i < 6 else i + 1 if i < 8 else size - 15 + i, 8, on)
        put(8, size - 1 - i if i < 8 else 7 if i == 8 else 14 - i, on)
    put(size - 8, 8, 1)

    k, right = 0, size - 1
    while right > 0:
        if right == 6:
            right = 5
        upward = ((right + 1) & 2) == 0
        for step in range(size):
            r = size - 1 - step if upward else step
            for c in (right, right - 1):
                if m[r][c] is not None:
                    continue
                bit = int(bits[k]) if k < len(bits) else 0
                k += 1
                m[r][c] = bit ^ (1 if (r + c) % 2 == 0 else 0)
        right -= 2
    return m


def qr_svg(text):
    m = qr_matrix(text)
    size = len(m) + 8
    d = "".join(f"M{c + 4} {r + 4}h1v1h-1z" for r, row in enumerate(m) for c, on in enumerate(row) if on)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" width="{size * 8}" '
            f'height="{size * 8}" shape-rendering="crispEdges"><rect width="100%" height="100%" fill="#fff"/>'
            f'<path d="{d}" fill="#000"/></svg>')
