"""Minimal UBJSON (Draft 12) decoder.

Only the subset that appears in .slp files is supported, which is enough to read
the trailing `metadata` object. Written by hand so the package stays dependency
free.
"""

import struct


class UbjsonError(ValueError):
    pass


_NUMERIC = {
    b"U": (1, "B"),   # uint8
    b"i": (1, "b"),   # int8
    b"I": (2, ">h"),  # int16
    b"l": (4, ">i"),  # int32
    b"L": (8, ">q"),  # int64
    b"d": (4, ">f"),  # float32
    b"D": (8, ">d"),  # float64
}


class _Reader:
    def __init__(self, buf, pos=0):
        self.buf = buf
        self.pos = pos

    def byte(self):
        if self.pos >= len(self.buf):
            raise UbjsonError("unexpected end of buffer")
        b = self.buf[self.pos : self.pos + 1]
        self.pos += 1
        return b

    def peek(self):
        return self.buf[self.pos : self.pos + 1]

    def take(self, n):
        if self.pos + n > len(self.buf):
            raise UbjsonError("unexpected end of buffer")
        chunk = self.buf[self.pos : self.pos + n]
        self.pos += n
        return chunk

    # -- value dispatch -------------------------------------------------
    def value(self, marker=None):
        m = marker if marker is not None else self.byte()
        if m == b"Z":
            return None
        if m == b"T":
            return True
        if m == b"F":
            return False
        if m in _NUMERIC:
            size, fmt = _NUMERIC[m]
            return struct.unpack(fmt, self.take(size))[0]
        if m == b"C":
            return self.take(1).decode("utf-8", "replace")
        if m == b"S":
            return self.string()
        if m == b"H":  # high-precision number, encoded like a string
            return self.string()
        if m == b"{":
            return self.obj()
        if m == b"[":
            return self.array()
        raise UbjsonError("unsupported UBJSON marker %r at %d" % (m, self.pos - 1))

    def length(self):
        m = self.byte()
        if m not in _NUMERIC:
            raise UbjsonError("bad length marker %r" % m)
        size, fmt = _NUMERIC[m]
        return struct.unpack(fmt, self.take(size))[0]

    def string(self):
        n = self.length()
        # Slippi writes UTF-8 here (the Shift-JIS names live in the binary
        # Game Start block, not in the metadata).
        return self.take(n).decode("utf-8", "replace")

    def _container_header(self):
        """Return (type_marker_or_None, count_or_None) for optimized containers."""
        typ = None
        count = None
        if self.peek() == b"$":
            self.pos += 1
            typ = self.byte()
        if self.peek() == b"#":
            self.pos += 1
            count = self.length()
        elif typ is not None:
            raise UbjsonError("optimized container has $ without #")
        return typ, count

    def obj(self):
        typ, count = self._container_header()
        out = {}
        if count is not None:
            for _ in range(count):
                key = self.string()
                out[key] = self.value(typ)
            return out
        while True:
            m = self.peek()
            if m == b"":
                raise UbjsonError("unterminated object")
            if m == b"}":
                self.pos += 1
                return out
            key = self.string()
            out[key] = self.value()

    def array(self):
        typ, count = self._container_header()
        out = []
        if count is not None:
            if typ == b"U":  # fast path for byte arrays
                return list(self.take(count))
            for _ in range(count):
                out.append(self.value(typ))
            return out
        while True:
            m = self.peek()
            if m == b"":
                raise UbjsonError("unterminated array")
            if m == b"]":
                self.pos += 1
                return out
            out.append(self.value())


def loads(buf, pos=0):
    """Decode one UBJSON value from `buf` starting at `pos`."""
    return _Reader(buf, pos).value()
