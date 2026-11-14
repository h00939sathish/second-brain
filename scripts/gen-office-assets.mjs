import fs from 'node:fs';
import path from 'node:path';
import zlib from 'node:zlib';
import { fileURLToPath } from 'node:url';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const ROOT_DIR = path.resolve(__dirname, '..');
const OUT_DIR = path.join(ROOT_DIR, 'src', 'assets', 'office');

// CRC32 table for PNG chunk checksums
const crcTable = new Uint32Array(256);
for (let n = 0; n < 256; n++) {
  let c = n;
  for (let k = 0; k < 8; k++) {
    c = (c & 1) ? (0xedb88320 ^ (c >>> 1)) : (c >>> 1);
  }
  crcTable[n] = c;
}

function crc32(buf) {
  let c = ~0;
  for (let i = 0; i < buf.length; i++) {
    c = crcTable[(c ^ buf[i]) & 0xff] ^ (c >>> 8);
  }
  return (~c) >>> 0;
}

function makeChunk(type, data) {
  const typeBuf = Buffer.from(type, 'ascii');
  const lenBuf = Buffer.alloc(4);
  lenBuf.writeUInt32BE(data.length, 0);

  const crcBuf = Buffer.alloc(4);
  const toCheck = Buffer.concat([typeBuf, data]);
  crcBuf.writeUInt32BE(crc32(toCheck), 0);

  return Buffer.concat([lenBuf, toCheck, crcBuf]);
}

function encodePNG(width, height, rgbaBuffer) {
  const signature = Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]);

  // IHDR
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(width, 0);
  ihdr.writeUInt32BE(height, 4);
  ihdr[8] = 8; // bit depth
  ihdr[9] = 6; // color type: RGBA
  ihdr[10] = 0; // compression
  ihdr[11] = 0; // filter
  ihdr[12] = 0; // interlace

  const ihdrChunk = makeChunk('IHDR', ihdr);

  // Scanlines with filter byte 0 (None)
  const scanlines = Buffer.alloc(height * (1 + width * 4));
  for (let y = 0; y < height; y++) {
    const scanlineOffset = y * (1 + width * 4);
    scanlines[scanlineOffset] = 0; // filter None
    const srcOffset = y * width * 4;
    rgbaBuffer.copy(scanlines, scanlineOffset + 1, srcOffset, srcOffset + width * 4);
  }

  const compressedData = zlib.deflateSync(scanlines);
  const idatChunk = makeChunk('IDAT', compressedData);
  const iendChunk = makeChunk('IEND', Buffer.alloc(0));

  return Buffer.concat([signature, ihdrChunk, idatChunk, iendChunk]);
}

class Canvas {
  constructor(width, height) {
    this.width = width;
    this.height = height;
    this.buffer = Buffer.alloc(width * height * 4, 0); // Transparent RGBA
  }

  setPixel(x, y, r, g, b, a = 255) {
    if (x < 0 || x >= this.width || y < 0 || y >= this.height) return;
    const offset = (y * this.width + x) * 4;
    this.buffer[offset] = r;
    this.buffer[offset + 1] = g;
    this.buffer[offset + 2] = b;
    this.buffer[offset + 3] = a;
  }

  fillRect(x, y, w, h, r, g, b, a = 255) {
    for (let py = y; py < y + h; py++) {
      for (let px = x; px < x + w; px++) {
        this.setPixel(px, py, r, g, b, a);
      }
    }
  }

  toPNG() {
    return encodePNG(this.width, this.height, this.buffer);
  }
}

// Draw a cute pixel character (32x32 frame)
function drawAgentCharacter(canvas, ox, oy, pose, frame) {
  // Shadow
  canvas.fillRect(ox + 8, oy + 28, 16, 2, 0, 0, 0, 90);

  // Chair
  canvas.fillRect(ox + 10, oy + 18, 12, 10, 30, 30, 36);
  canvas.fillRect(ox + 14, oy + 26, 4, 3, 20, 20, 24);

  // Body / Shirt (Gold theme #c9a86a / dark tech aesthetic)
  const breathe = (pose === 'idle' || pose === 'waiting') && frame % 2 === 1 ? -1 : 0;
  canvas.fillRect(ox + 11, oy + 16 + breathe, 10, 9, 201, 168, 106); // #c9a86a
  canvas.fillRect(ox + 12, oy + 17 + breathe, 8, 8, 40, 40, 48);   // Jacket

  // Head / Skin
  canvas.fillRect(ox + 11, oy + 8 + breathe, 10, 8, 255, 219, 172);

  // Hair / Visor
  canvas.fillRect(ox + 10, oy + 6 + breathe, 12, 4, 35, 35, 45);
  canvas.fillRect(ox + 9, oy + 8 + breathe, 3, 5, 35, 35, 45);

  // Eyes / Expression
  if (pose === 'typing') {
    // Focus down at screen
    canvas.setPixel(ox + 13, oy + 11 + breathe, 16, 185, 129); // green terminal reflect
    canvas.setPixel(ox + 17, oy + 11 + breathe, 16, 185, 129);
  } else if (pose === 'reading') {
    // Looking at tablet
    canvas.setPixel(ox + 13, oy + 12 + breathe, 6, 182, 212); // cyan glow
    canvas.setPixel(ox + 17, oy + 12 + breathe, 6, 182, 212);
  } else if (pose === 'waiting') {
    // Looking up / waiting
    canvas.setPixel(ox + 13, oy + 10 + breathe, 239, 68, 68);
    canvas.setPixel(ox + 17, oy + 10 + breathe, 239, 68, 68);
  } else if (pose === 'stale') {
    // Desaturated grey
    canvas.setPixel(ox + 13, oy + 11, 120, 120, 130);
    canvas.setPixel(ox + 17, oy + 11, 120, 120, 130);
  } else {
    // Idle / blinking
    if (frame === 1) {
      canvas.setPixel(ox + 13, oy + 11 + breathe, 30, 30, 35);
      canvas.setPixel(ox + 17, oy + 11 + breathe, 30, 30, 35);
    } else {
      canvas.fillRect(ox + 13, oy + 11 + breathe, 2, 1, 30, 30, 35);
      canvas.fillRect(ox + 17, oy + 11 + breathe, 2, 1, 30, 30, 35);
    }
  }

  // Workstation Desk & Arms according to pose
  if (pose === 'typing') {
    // Desk surface
    canvas.fillRect(ox + 6, oy + 23, 20, 3, 55, 55, 65);
    // Monitor
    canvas.fillRect(ox + 11, oy + 19, 10, 4, 16, 185, 129, 200);
    // Arms typing animation
    const tap = frame % 2 === 0 ? 0 : 1;
    canvas.fillRect(ox + 8, oy + 21 + tap, 4, 2, 255, 219, 172);
    canvas.fillRect(ox + 20, oy + 22 - tap, 4, 2, 255, 219, 172);
  } else if (pose === 'reading') {
    // Holding tablet/doc
    canvas.fillRect(ox + 6, oy + 23, 20, 3, 55, 55, 65);
    canvas.fillRect(ox + 12, oy + 18, 8, 6, 6, 182, 212, 220); // Tablet
    canvas.fillRect(ox + 10, oy + 20, 2, 3, 255, 219, 172);
    canvas.fillRect(ox + 20, oy + 20, 2, 3, 255, 219, 172);
  } else if (pose === 'waiting') {
    // Coffee mug & desk
    canvas.fillRect(ox + 6, oy + 23, 20, 3, 55, 55, 65);
    canvas.fillRect(ox + 20, oy + 20, 3, 3, 240, 240, 240); // Mug
    canvas.setPixel(ox + 21, oy + 19, 180, 180, 180); // Steam
    canvas.fillRect(ox + 10, oy + 21, 4, 2, 255, 219, 172);
  } else if (pose === 'stale') {
    // Static greyed desk
    canvas.fillRect(ox + 6, oy + 23, 20, 3, 40, 40, 45);
    canvas.fillRect(ox + 11, oy + 19, 10, 4, 70, 70, 75);
    canvas.fillRect(ox + 10, oy + 22, 12, 2, 130, 130, 135);
  } else {
    // Idle / Lounge armrest pose
    canvas.fillRect(ox + 8, oy + 21, 3, 4, 255, 219, 172);
    canvas.fillRect(ox + 21, oy + 21, 3, 4, 255, 219, 172);
  }
}

// Generate Pose Sprite Sheet (32px high, width = 32 * frameCount)
function generatePoseSheet(pose, frameCount) {
  const canvas = new Canvas(32 * frameCount, 32);
  for (let f = 0; f < frameCount; f++) {
    drawAgentCharacter(canvas, f * 32, 0, pose, f);
  }
  return canvas.toPNG();
}

// Generate Static Office Tilemap (256x256)
function generateTilemap() {
  const canvas = new Canvas(256, 256);

  // 1. Dark Room Background
  canvas.fillRect(0, 0, 256, 256, 12, 12, 15);

  // 2. Wall border at top
  canvas.fillRect(0, 0, 256, 28, 20, 20, 25);
  canvas.fillRect(0, 26, 256, 2, 201, 168, 106, 80); // Accent gold trim

  // 3. Architectural Floor Grid
  for (let y = 28; y < 256; y += 16) {
    for (let x = 0; x < 256; x += 16) {
      canvas.fillRect(x, y, 15, 15, 18, 18, 22);
      canvas.setPixel(x + 15, y, 28, 28, 35);
      canvas.setPixel(x, y + 15, 28, 28, 35);
    }
  }

  // 4. Desk Pods (Desks zone: Top half)
  for (let row = 0; row < 3; row++) {
    for (let col = 0; col < 4; col++) {
      const dx = 24 + col * 56;
      const dy = 44 + row * 40;
      // Workstation desk footprint
      canvas.fillRect(dx, dy, 38, 20, 35, 35, 42);
      canvas.fillRect(dx + 2, dy + 2, 34, 16, 25, 25, 30);
      // Keyboard & cable
      canvas.fillRect(dx + 12, dy + 8, 14, 6, 45, 45, 55);
      canvas.fillRect(dx + 18, dy + 3, 2, 5, 201, 168, 106, 120);
    }
  }

  // 5. Lounge / Deliberation Zone (Bottom half)
  canvas.fillRect(16, 172, 224, 72, 22, 22, 28);
  canvas.fillRect(16, 172, 224, 2, 201, 168, 106, 60);

  // Coffee counter & rugs
  canvas.fillRect(32, 186, 64, 44, 40, 40, 48);
  canvas.fillRect(36, 190, 56, 36, 30, 30, 38);
  canvas.fillRect(120, 184, 104, 48, 26, 26, 34);

  return canvas.toPNG();
}

function main() {
  fs.mkdirSync(OUT_DIR, { recursive: true });

  const assets = [
    { name: 'typing.png', data: generatePoseSheet('typing', 3) },
    { name: 'reading.png', data: generatePoseSheet('reading', 3) },
    { name: 'waiting.png', data: generatePoseSheet('waiting', 3) },
    { name: 'idle.png', data: generatePoseSheet('idle', 3) },
    { name: 'stale.png', data: generatePoseSheet('stale', 1) },
    { name: 'tilemap.png', data: generateTilemap() },
  ];

  for (const asset of assets) {
    const dest = path.join(OUT_DIR, asset.name);
    fs.writeFileSync(dest, asset.data);
    console.log(`Generated ${asset.name} (${asset.data.length} bytes)`);
  }
  console.log('All pixel office assets generated successfully.');
}

main();
