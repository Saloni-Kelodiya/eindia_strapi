// Backdrop / background images must be 16:9 (movie backdrop, celebrity profile_bg_poster).
// The real downloaded image is measured; anything else is skipped and the field stays empty.
import sharp from 'sharp';

export const SIXTEEN_NINE = 16 / 9;

export class ShapeError extends Error {}

/** Throws ShapeError unless the image is within 5% of the wanted aspect ratio. */
export const assertAspect = async (buf: Buffer, aspect = SIXTEEN_NINE, tolerance = 0.05) => {
  const { width, height } = await sharp(buf).metadata();
  if (!width || !height) throw new ShapeError('image size unknown');
  const ratio = width / height;
  if (Math.abs(ratio - aspect) / aspect > tolerance) {
    throw new ShapeError(`image is ${width}x${height}, not 16:9`);
  }
  return { width, height };
};
