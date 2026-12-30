"""Read small, single-disk in-memory packages without trusting ZIP expansion sizes."""
from contextlib import contextmanager
import io
import struct
import zipfile
import zlib

CHUNK = 64 << 10


def _check(ok):
    if not ok:
        raise ValueError("invalid ZIP structure, integrity or resource limit")


def _directory(data, maximum):
    # Bound metadata *before* ZipFile allocates a ZipInfo for each central record.
    end = data.rfind(b"PK\x05\x06", max(0, len(data) - 65557))
    _check(end >= 0 and end + 22 <= len(data))
    disk, start, here, count, size, offset, comment = struct.unpack_from("<4H2IH", data, end + 4)
    _check(not disk and not start and here == count and end + 22 + comment == len(data))
    if end >= 20 and data[end-20:end-16] == b"PK\x06\x07":
        # Accept the single-volume ZIP64 directory supported by Python's ZipFile.
        drive, pos, drives = struct.unpack_from("<IQI", data, end - 16)
        _check(drive == 0 and drives == 1 and pos + 76 == end and data[pos:pos+4] == b"PK\x06\x06")
        length, _, _, disk, start, here, count, size, offset = struct.unpack_from("<Q2H2I4Q", data, pos + 4)
        _check(length == 44 and not disk and not start and here == count)
        end = pos
    _check(count <= maximum and size <= 8 << 20 and offset + size == end)
    for _ in range(count):
        _check(offset + 46 <= end and data[offset:offset+4] == b"PK\x01\x02")
        offset += 46 + sum(struct.unpack_from("<3H", data, offset + 28))
    _check(offset == end)
    return count


@contextmanager
def open_zip(data, limit, members=4096):
    _check(len(data) <= limit + (8 << 20))
    count = _directory(data, members)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        infos = archive.infolist()
        _check(len(infos) == count and sum(item.file_size for item in infos) <= limit)
        for item in infos:
            _check(item.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                   and item.orig_filename == item.filename and not item.flag_bits & 1)
        yield archive


def chunks(data, archive, item):
    """Validate actual DEFLATE EOF, length and CRC, including for a zero-byte claim.

    ZipExtFile bounds *returned* bytes by the directory size. A forged prefix
    CRC can therefore hide excess output. Bound zlib itself and forbid trailers.
    """
    with archive.open(item):
        # ZipFile checks the local name, flags and overlap before any inflation.
        flags, method = struct.unpack_from("<HH", data, item.header_offset + 6)
        name, extra = struct.unpack_from("<HH", data, item.header_offset + 26)
        begin = item.header_offset + 30 + name + extra
        _check(method == item.compress_type and flags == item.flag_bits)
        if not flags & 8:
            crc, packed, expanded = struct.unpack_from("<III", data, item.header_offset + 14)
            _check(crc == item.CRC and packed in (item.compress_size, 0xffffffff)
                   and expanded in (item.file_size, 0xffffffff))
    end = begin + item.compress_size
    _check(end <= len(data))
    inflate = zlib.decompressobj(-15) if method == zipfile.ZIP_DEFLATED else None
    remaining, checksum = item.file_size, 0
    for pos in range(begin, end, CHUNK):
        piece = data[pos:min(pos + CHUNK, end)]
        while piece:
            if inflate is not None:
                _check(not inflate.eof)
                try:
                    block = inflate.decompress(piece, min(CHUNK, remaining + 1))
                except zlib.error as exc:
                    raise ValueError("invalid ZIP DEFLATE stream") from exc
                piece = inflate.unconsumed_tail
                _check(not inflate.unused_data)
            else:
                block, piece = piece, b""
            remaining -= len(block)
            _check(remaining >= 0)
            checksum = zlib.crc32(block, checksum)
            if block:
                yield block
    _check(remaining == 0 and checksum == item.CRC and (inflate is None or inflate.eof))


def member(data, archive, item):
    result = io.BytesIO()
    for block in chunks(data, archive, item):
        result.write(block)
    return result.getvalue()
