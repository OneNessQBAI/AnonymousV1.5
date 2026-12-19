/**
 * Generate the PWA icons.
 *
 * The icons are drawn from scratch as PNGs so the repository carries no
 * binary blobs that cannot be regenerated: a dark plate, a neon ring and
 * the ANON15 mark.
 *
 *   node scripts/make-icons.mjs
 */

import { deflateSync } from 'node:zlib';
import { mkdirSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const outDir = join(here, '..', 'public', 'icons');

const BG = [7, 9, 11, 255];
const NEON = [0, 255, 156, 255];
const DIM = [0, 168, 102, 255];

function crc32(buffer) {
  let crc = 0xffffffff;
  for (const byte of buffer) {
    crc ^= byte;
    for (let bit = 0; bit < 8; bit += 1) {
      crc = crc & 1 ? (crc >>> 1) ^ 0xedb88320 : crc >>> 1;
    }
  }
  return (crc ^ 0xffffffff) >>> 0;
}

function chunk(type, data) {
  const length = Buffer.alloc(4);
  length.writeUInt32BE(data.length, 0);
  const body = Buffer.concat([Buffer.from(type, 'ascii'), data]);
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(crc32(body), 0);
  return Buffer.concat([length, body, crc]);
}

function png(size, pixels) {
  const header = Buffer.alloc(13);
  header.writeUInt32BE(size, 0);
  header.writeUInt32BE(size, 4);
  header[8] = 8; // bit depth
  header[9] = 6; // RGBA
  const raw = Buffer.alloc((size * 4 + 1) * size);
  for (let y = 0; y < size; y += 1) {
    raw[y * (size * 4 + 1)] = 0; // filter: none
    pixels.copy(raw, y * (size * 4 + 1) + 1, y * size * 4, (y + 1) * size * 4);
  }
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk('IHDR', header),
    chunk('IDAT', deflateSync(raw, { level: 9 })),
    chunk('IEND', Buffer.alloc(0)),
  ]);
}

function draw(size, maskable) {
  const pixels = Buffer.alloc(size * size * 4);
  const centre = (size - 1) / 2;
  const outer = size * (maskable ? 0.28 : 0.38);
  const inner = size * (maskable ? 0.2 : 0.3);
  const barHeight = size * 0.055;
  const barWidth = size * 0.26;

  const set = (x, y, colour) => {
    const offset = (y * size + x) * 4;
    pixels[offset] = colour[0];
    pixels[offset + 1] = colour[1];
    pixels[offset + 2] = colour[2];
    pixels[offset + 3] = colour[3];
  };

  for (let y = 0; y < size; y += 1) {
    for (let x = 0; x < size; x += 1) {
      set(x, y, BG);
    }
  }

  // The ring.
  for (let y = 0; y < size; y += 1) {
    for (let x = 0; x < size; x += 1) {
      const dx = x - centre;
      const dy = y - centre;
      const distance = Math.sqrt(dx * dx + dy * dy);
      if (distance <= outer && distance >= inner) {
        const onTop = dy < -inner * 0.35;
        set(x, y, onTop ? NEON : DIM);
      }
    }
  }

  // The ANON15 mark: three bars, like a signal.
  for (let index = 0; index < 3; index += 1) {
    const barWidthNow = barWidth * (1 - index * 0.22);
    const offsetX = centre - barWidthNow / 2;
    const offsetY = centre - barHeight * 1.6 + index * barHeight * 1.7;
    for (let y = Math.floor(offsetY); y < offsetY + barHeight; y += 1) {
      for (let x = Math.floor(offsetX); x < offsetX + barWidthNow; x += 1) {
        if (x >= 0 && x < size && y >= 0 && y < size) set(x, y, NEON);
      }
    }
  }

  return pixels;
}

mkdirSync(outDir, { recursive: true });

for (const [name, size, maskable] of [
  ['icon-192.png', 192, false],
  ['icon-512.png', 512, false],
  ['maskable-512.png', 512, true],
]) {
  const file = join(outDir, name);
  writeFileSync(file, png(size, draw(size, maskable)));
  console.log(`wrote ${file}`);
}
