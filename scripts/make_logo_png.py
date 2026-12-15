#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成一个透明底 PNG（无第三方库），供上传用"""
import struct, zlib, sys

def make_png(path, w=300, h=300):
    rows = []
    for y in range(h):
        row = bytearray([0])
        for x in range(w):
            dx, dy = x - w / 2, y - h / 2
            inside = dx * dx + dy * dy <= (w * 0.4) ** 2
            row += bytes([255, 200, 60, 255]) if inside else bytes([0, 0, 0, 0])
        rows.append(bytes(row))
    raw = b''.join(rows)
    def chunk(tag, data):
        c = struct.pack('>I', len(data)) + tag + data
        return c + struct.pack('>I', zlib.crc32(tag + data) & 0xffffffff)
    png = b'\x89PNG\r\n\x1a\n'
    png += chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 6, 0, 0, 0))
    png += chunk(b'IDAT', zlib.compress(raw, 9))
    png += chunk(b'IEND', b'')
    open(path, 'wb').write(png)
    print('wrote', path, len(png))

make_png(sys.argv[1] if len(sys.argv) > 1 else '/tmp/logo.png')
