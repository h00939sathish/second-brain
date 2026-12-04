import { rgbaToHex } from '../core/assets/colorUtils.js';
import {
  CARPET_GRID_COLS,
  CARPET_MARCHING_SQUARES_COUNT,
  CARPET_TILE_SIZE,
  FLOOR_TILE_SIZE,
  PET_FRAME_H,
  PET_FRAME_W_LARGE,
  PET_FRAME_W_SMALL,
  PET_IDLE_FRAMES_VERT,
  PET_IMAGE_HEIGHT,
  PET_IMAGE_WIDTH,
  PET_WALK_FRAMES_HORIZ,
  PET_WALK_FRAMES_VERT,
  WALL_BITMASK_COUNT,
  WALL_GRID_COLS,
  WALL_PIECE_HEIGHT,
  WALL_PIECE_WIDTH,
} from '../core/assets/constants.js';
import { DEFAULT_CHARACTER_PROFILES } from '../core/defaultCharacterProfiles.js';
import { CharacterRenderer } from '../characters/renderer.js';
import { loadWardrobe } from '../characters/loadWardrobe.js';
import { sheetToOfficeSprites } from '../characters/officeSprites.js';
import { withRepeatClothes } from '../characters/repeatClothes.js';
import { setFloorSprites } from '../office/floorTiles.js';
import { setWallSprites } from '../office/wallTiles.js';
import { setCarpetSprites } from '../office/sprites/carpetTiles.js';
import { setPetTemplates } from '../office/sprites/petSpriteData.js';
import { setCharacterTemplates } from '../office/sprites/spriteData.js';
import { buildDynamicCatalog } from '../office/layout/furnitureCatalog.js';
import type { OfficeLayout } from '../office/types.js';

interface DecodedPng {
  width: number;
  height: number;
  data: Uint8ClampedArray;
}

interface AssetIndex {
  floors: string[];
  walls: string[];
  defaultLayout: string;
}

interface CatalogItem {
  id: string;
  name: string;
  label: string;
  category: string;
  furniturePath: string;
  width: number;
  height: number;
  footprintW: number;
  footprintH: number;
  isDesk: boolean;
  canPlaceOnWalls?: boolean;
  canPlaceOnSurfaces?: boolean;
  backgroundTiles?: number;
  groupId?: string;
  orientation?: string;
  state?: string;
  mirrorSide?: boolean;
  rotationScheme?: string;
  animationGroup?: string;
  frame?: number;
}

async function decodePng(url: string): Promise<DecodedPng> {
  const res = await fetch(url);
  if (!res.ok) {
    throw new Error(`Failed to fetch PNG: ${url} (${res.status})`);
  }
  const blob = await res.blob();
  const bitmap = await createImageBitmap(blob);
  const canvas = document.createElement('canvas');
  canvas.width = bitmap.width;
  canvas.height = bitmap.height;
  const ctx = canvas.getContext('2d', { willReadFrequently: true });
  if (!ctx) {
    bitmap.close();
    throw new Error('Failed to create 2d canvas context');
  }
  ctx.drawImage(bitmap, 0, 0);
  bitmap.close();
  const imageData = ctx.getImageData(0, 0, canvas.width, canvas.height);
  return { width: canvas.width, height: canvas.height, data: imageData.data };
}

function readSprite(
  png: DecodedPng,
  width: number,
  height: number,
  offsetX = 0,
  offsetY = 0,
): string[][] {
  const sprite: string[][] = [];
  for (let y = 0; y < height; y++) {
    const row: string[] = [];
    for (let x = 0; x < width; x++) {
      const idx = ((offsetY + y) * png.width + (offsetX + x)) * 4;
      row.push(rgbaToHex(png.data[idx], png.data[idx + 1], png.data[idx + 2], png.data[idx + 3]));
    }
    sprite.push(row);
  }
  return sprite;
}

function parseCarpet(png: DecodedPng): string[][][] {
  const sprites: string[][][] = [];
  for (let msCase = 0; msCase < CARPET_MARCHING_SQUARES_COUNT; msCase++) {
    const ox = (msCase % CARPET_GRID_COLS) * CARPET_TILE_SIZE;
    const oy = Math.floor(msCase / CARPET_GRID_COLS) * CARPET_TILE_SIZE;
    sprites.push(readSprite(png, CARPET_TILE_SIZE, CARPET_TILE_SIZE, ox, oy));
  }
  return sprites;
}

interface RawPetFrames {
  walkDown: string[][][];
  idleDown: string[][][];
  walkUp: string[][][];
  idleUp: string[][][];
  walkRight: string[][][];
}

function parsePet(png: DecodedPng): RawPetFrames {
  function extractFrame(ox: number, oy: number, w: number, h: number): string[][] {
    return readSprite(png, w, h, ox, oy);
  }

  const walkDown: string[][][] = [];
  for (let f = 0; f < PET_WALK_FRAMES_VERT; f++) {
    walkDown.push(extractFrame(f * PET_FRAME_W_SMALL, 0, PET_FRAME_W_SMALL, PET_FRAME_H));
  }
  const idleDown: string[][][] = [];
  for (let f = 0; f < PET_IDLE_FRAMES_VERT; f++) {
    idleDown.push(
      extractFrame(
        (PET_WALK_FRAMES_VERT + f) * PET_FRAME_W_SMALL,
        0,
        PET_FRAME_W_SMALL,
        PET_FRAME_H,
      ),
    );
  }

  const walkUp: string[][][] = [];
  for (let f = 0; f < PET_WALK_FRAMES_VERT; f++) {
    walkUp.push(extractFrame(f * PET_FRAME_W_SMALL, PET_FRAME_H, PET_FRAME_W_SMALL, PET_FRAME_H));
  }
  const idleUp: string[][][] = [];
  for (let f = 0; f < PET_IDLE_FRAMES_VERT; f++) {
    idleUp.push(
      extractFrame(
        (PET_WALK_FRAMES_VERT + f) * PET_FRAME_W_SMALL,
        PET_FRAME_H,
        PET_FRAME_W_SMALL,
        PET_FRAME_H,
      ),
    );
  }

  const walkRight: string[][][] = [];
  for (let f = 0; f < PET_WALK_FRAMES_HORIZ; f++) {
    walkRight.push(
      extractFrame(f * PET_FRAME_W_LARGE, PET_FRAME_H * 2, PET_FRAME_W_LARGE, PET_FRAME_H),
    );
  }

  return { walkDown, walkUp, walkRight, idleDown, idleUp };
}

let loadedPromise: Promise<OfficeLayout> | null = null;

export function loadOfficeAssets(): Promise<OfficeLayout> {
  if (loadedPromise) return loadedPromise;

  loadedPromise = (async () => {
    const base = '/assets/';

    // 1. Fetch metadata in parallel
    const [assetIndex, catalog, layout] = await Promise.all([
      fetch(`${base}asset-index.json`).then((r) => r.json()) as Promise<AssetIndex>,
      fetch(`${base}furniture-catalog.json`).then((r) => r.json()) as Promise<CatalogItem[]>,
      fetch(`${base}default-layout-1.json`).then((r) => r.json()) as Promise<OfficeLayout>,
    ]);

    // 2. Decode floors
    const floorSprites: string[][][] = [];
    for (const file of assetIndex.floors) {
      const png = await decodePng(`${base}floors/${file}`);
      floorSprites.push(readSprite(png, FLOOR_TILE_SIZE, FLOOR_TILE_SIZE));
    }
    setFloorSprites(floorSprites);

    // 3. Decode walls
    const wallSets: string[][][][] = [];
    for (const file of assetIndex.walls) {
      const png = await decodePng(`${base}walls/${file}`);
      const set: string[][][] = [];
      for (let mask = 0; mask < WALL_BITMASK_COUNT; mask++) {
        const ox = (mask % WALL_GRID_COLS) * WALL_PIECE_WIDTH;
        const oy = Math.floor(mask / WALL_GRID_COLS) * WALL_PIECE_HEIGHT;
        set.push(readSprite(png, WALL_PIECE_WIDTH, WALL_PIECE_HEIGHT, ox, oy));
      }
      wallSets.push(set);
    }
    setWallSprites(wallSets);

    // 4. Decode carpets
    const carpetFiles = ['carpet_0.png', 'carpet_1.png', 'carpet_2.png'];
    const carpetSets: string[][][][] = [];
    for (const file of carpetFiles) {
      try {
        const png = await decodePng(`${base}carpets/${file}`);
        carpetSets.push(parseCarpet(png));
      } catch {
        // Optional
      }
    }
    if (carpetSets.length > 0) {
      setCarpetSprites(carpetSets);
    }

    // 5. Decode furniture
    const furnitureSprites: Record<string, string[][]> = {};
    await Promise.all(
      catalog.map(async (entry) => {
        try {
          const png = await decodePng(`${base}${entry.furniturePath}`);
          furnitureSprites[entry.id] = readSprite(png, entry.width, entry.height);
        } catch (err) {
          console.warn(`Could not decode furniture item ${entry.id}:`, err);
        }
      }),
    );
    buildDynamicCatalog({
      catalog: catalog as any,
      sprites: furnitureSprites,
    });

    // 6. Decode pets
    const petFiles = ['pets/claudio/pet.png', 'pets/gitcat/pet.png'];
    const petTemplates: RawPetFrames[] = [];
    for (const file of petFiles) {
      try {
        const png = await decodePng(`${base}${file}`);
        petTemplates.push(parsePet(png));
      } catch {
        // Optional
      }
    }
    if (petTemplates.length > 0) {
      setPetTemplates(petTemplates);
    }

    // 7. Load wardrobe and render default character sheets
    try {
      const wardrobe = await loadWardrobe();
      const renderer = new CharacterRenderer(wardrobe);
      const characterTemplates = DEFAULT_CHARACTER_PROFILES.map((p) => {
        const sheet = renderer.sheet(p);
        return sheetToOfficeSprites(sheet);
      });

      setCharacterTemplates(characterTemplates, (palette, repeat, _blink) => {
        const profile = DEFAULT_CHARACTER_PROFILES[palette % DEFAULT_CHARACTER_PROFILES.length];
        if (!profile) return null;
        const worn = repeat > 0 ? withRepeatClothes(profile, repeat) : profile;
        const sheet = renderer.sheet(worn);
        return sheetToOfficeSprites(sheet);
      });
    } catch (err) {
      console.warn('Could not load character wardrobe, using fallback:', err);
    }

    return layout;
  })();

  return loadedPromise;
}
