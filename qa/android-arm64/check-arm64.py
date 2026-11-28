"""Confirm arm64-v8a shared objects are really AArch64 and 16 KiB aligned."""
import struct
import sys
from zipfile import ZipFile

HEADER = struct.Struct("<16sHHIQQQIHHHHHH")
PROGRAM = struct.Struct("<IIQQQQQQ")
PAGE = 16384


def check(path):
    with ZipFile(path) as apk:
        libs = [m for m in apk.infolist()
                if m.filename.startswith("lib/arm64-v8a/") and m.filename.endswith(".so")]
        if not libs or len({m.filename for m in libs}) != len(libs):
            raise ValueError("No unique arm64-v8a shared libraries")
        for lib in libs:
            with apk.open(lib) as f:
                raw = f.read(HEADER.size)
                ident, kind, machine, _, _, offset, _, _, _, esize, count, *_ = HEADER.unpack(raw)
                if ident[:7] != b"\x7fELF\x02\x01\x01" or kind != 3 or machine != 183:
                    raise ValueError(f"Not a shared AArch64 ELF: {lib.filename}")
                if offset < HEADER.size or esize != PROGRAM.size or not 0 < count <= 1024 or (
                    offset + count * esize > min(lib.file_size, 1024 * 1024)
                ):
                    raise ValueError(f"Invalid program header table: {lib.filename}")
                f.seek(offset)
                loads = 0
                for _ in range(count):
                    p_type, _, foffset, vaddr, _, size, memory, align = PROGRAM.unpack(f.read(esize))
                    if p_type != 1:
                        continue
                    loads += 1
                    if (align < PAGE or align & (align - 1) or (foffset - vaddr) % PAGE or
                            foffset + size > lib.file_size or size > memory):
                        raise ValueError(f"Invalid or sub-16 KiB PT_LOAD alignment: {lib.filename}")
                if loads == 0:
                    raise ValueError(f"No PT_LOAD segments: {lib.filename}")
                print(f"{lib.filename}: ELF64 AArch64, {loads} aligned PT_LOAD segments")


if __name__ == "__main__":
    check(sys.argv[1])
