/** Longest side and size a reduced image aims at: within every provider's limits. */
export const SHRINK_MAX_SIDE = 2048;
export const SHRINK_MAX_BYTES = 3_500_000;
const ATTEMPTS = 6;

export interface Shrunk {
  blob: Blob;
  name: string;
}

/** The size a picture is reduced to, keeping its proportions. */
export function shrunkSize(width: number, height: number, maxSide = SHRINK_MAX_SIDE) {
  const scale = Math.min(1, maxSide / Math.max(width, height, 1));
  return {
    width: Math.max(1, Math.round(width * scale)),
    height: Math.max(1, Math.round(height * scale)),
  };
}

function draw(source: ImageBitmap, width: number, height: number, type: string): Promise<Blob> {
  const canvas = document.createElement('canvas');
  canvas.width = width;
  canvas.height = height;
  const context = canvas.getContext('2d');
  if (!context) return Promise.reject(new Error('Canvas is not available'));
  if (type === 'image/jpeg') {
    // JPEG has no transparency: transparent parts become white, not black.
    context.fillStyle = 'white';
    context.fillRect(0, 0, width, height);
  }
  context.drawImage(source, 0, 0, width, height);
  return new Promise((resolve, reject) => {
    canvas.toBlob(
      (blob) => (blob ? resolve(blob) : reject(new Error('The image could not be encoded'))),
      type,
      0.85,
    );
  });
}

/** A smaller copy of an image, made in the browser. PNG stays PNG while it is small enough. */
export async function shrinkImage(file: Blob, name: string): Promise<Shrunk> {
  const source = await createImageBitmap(file);
  try {
    let type = file.type === 'image/png' || file.type === 'image/gif' ? 'image/png' : 'image/jpeg';
    let side = SHRINK_MAX_SIDE;
    for (let attempt = 0; attempt < ATTEMPTS; attempt++) {
      const size = shrunkSize(source.width, source.height, side);
      const blob = await draw(source, size.width, size.height, type);
      if (blob.size <= SHRINK_MAX_BYTES) {
        const extension = type === 'image/png' ? 'png' : 'jpg';
        return { blob, name: `${name.replace(/\.[a-z0-9]+$/i, '')}.${extension}` };
      }
      if (type === 'image/png') type = 'image/jpeg';
      else side = Math.round(side * 0.75);
    }
    throw new Error('The image stays too large');
  } finally {
    source.close();
  }
}
