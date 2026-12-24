// Convert one image into a Kindle-safe PNG or JPEG.
//
// - Decodes anything ImageIO can read (JPEG, PNG, GIF, WebP, AVIF, HEIC, TIFF, ...),
//   falling back to NSImage for formats like SVG/PDF.
// - Animated images (GIF/APNG/WebP/AVIF/HEICS, or any frames with a delay time): keeps the
//   last frame. Other multi-image files
//   (HEIC, MPO, TIFF, ICO): keeps the primary image, not a thumbnail or depth map.
// - Applies EXIF orientation, so phone photos are upright.
// - Flattens transparency onto white, converts to sRGB, downsizes to fit maxWidth x maxHeight
//   (never upscales).
// - JPEG sources stay JPEG. Others become PNG, unless the PNG is large and a JPEG is less than
//   half its size (photos delivered as WebP/AVIF/PNG); diagrams and screenshots stay PNG.
//
// Usage: imgconv <input> <output-path-without-extension> <maxWidth> <maxHeight>
// Prints one JSON line: {"path":..., "format":..., "width":..., "height":..., "frames":...}

import AppKit
import Foundation
import ImageIO
import UniformTypeIdentifiers

func fail(_ msg: String) -> Never {
  FileHandle.standardError.write((msg + "\n").data(using: .utf8)!)
  exit(1)
}

let args = CommandLine.arguments
guard args.count == 5, let maxWidth = Int(args[3]), let maxHeight = Int(args[4]) else {
  fail("usage: imgconv <input> <output-without-ext> <maxWidth> <maxHeight>")
}
let inURL = URL(fileURLWithPath: args[1])

let animatedTypes: Set<String> = [
  UTType.gif.identifier, UTType.png.identifier, UTType.webP.identifier, "public.avis", "public.heics",
]

/// True if frame `i` carries animation timing (e.g. GIF/APNG/WebP/HEICS/AVIS "DelayTime").
func hasDelayTime(_ src: CGImageSource, _ i: Int) -> Bool {
  guard let props = CGImageSourceCopyPropertiesAtIndex(src, i, nil) as? [String: Any] else { return false }
  return props.values.contains { ($0 as? [String: Any])?.keys.contains { $0.contains("DelayTime") } ?? false }
}

var image: CGImage?
var frames = 1
var isJPEG = false
if let src = CGImageSourceCreateWithURL(inURL as CFURL, nil), CGImageSourceGetCount(src) > 0 {
  let type = (CGImageSourceGetType(src) as String?) ?? ""
  let count = CGImageSourceGetCount(src)
  isJPEG = type == UTType.jpeg.identifier
  let animated = count > 1 && (animatedTypes.contains(type) || hasDelayTime(src, 1))
  let index = animated ? count - 1 : CGImageSourceGetPrimaryImageIndex(src)
  if animated { frames = count }
  // A full-size "thumbnail" is the ImageIO way to get pixels with EXIF orientation applied.
  let props = CGImageSourceCopyPropertiesAtIndex(src, index, nil) as? [CFString: Any]
  let pw = props?[kCGImagePropertyPixelWidth] as? Int ?? 0
  let ph = props?[kCGImagePropertyPixelHeight] as? Int ?? 0
  if pw > 0 && ph > 0 {
    let opts: [CFString: Any] = [
      kCGImageSourceCreateThumbnailFromImageAlways: true,
      kCGImageSourceCreateThumbnailWithTransform: true,
      kCGImageSourceThumbnailMaxPixelSize: max(pw, ph),
    ]
    image = CGImageSourceCreateThumbnailAtIndex(src, index, opts as CFDictionary)
  }
  if image == nil { image = CGImageSourceCreateImageAtIndex(src, index, nil) }
}
if image == nil, let ns = NSImage(contentsOf: inURL) {
  var rect = NSRect(origin: .zero, size: ns.size)
  image = ns.cgImage(forProposedRect: &rect, context: nil, hints: nil)
}
guard let img = image else { fail("cannot decode \(inURL.path)") }

let scale = min(1.0, Double(maxWidth) / Double(img.width), Double(maxHeight) / Double(img.height))
let w = max(1, Int((Double(img.width) * scale).rounded()))
let h = max(1, Int((Double(img.height) * scale).rounded()))

guard let srgb = CGColorSpace(name: CGColorSpace.sRGB),
  let ctx = CGContext(
    data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0, space: srgb,
    bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue)
else { fail("cannot create drawing context") }
ctx.setFillColor(CGColor(red: 1, green: 1, blue: 1, alpha: 1))
ctx.fill(CGRect(x: 0, y: 0, width: w, height: h))
ctx.interpolationQuality = .high
ctx.draw(img, in: CGRect(x: 0, y: 0, width: w, height: h))
guard let out = ctx.makeImage() else { fail("cannot render image") }

func encode(_ image: CGImage, _ type: UTType, _ props: [CFString: Any]) -> Data? {
  let data = NSMutableData()
  guard let dst = CGImageDestinationCreateWithData(data, type.identifier as CFString, 1, nil) else { return nil }
  CGImageDestinationAddImage(dst, image, props as CFDictionary)
  return CGImageDestinationFinalize(dst) ? data as Data : nil
}

let jpegProps: [CFString: Any] = [kCGImageDestinationLossyCompressionQuality: 0.85]
var ext = "jpg"
var bytes = isJPEG ? encode(out, .jpeg, jpegProps) : nil
if !isJPEG {
  ext = "png"
  bytes = encode(out, .png, [:])
  if let png = bytes, png.count > 300_000, let jpeg = encode(out, .jpeg, jpegProps), jpeg.count * 2 < png.count {
    ext = "jpg"
    bytes = jpeg
  }
}
guard let data = bytes else { fail("cannot encode \(inURL.path)") }
let outURL = URL(fileURLWithPath: args[2] + "." + ext)
do { try data.write(to: outURL) } catch { fail("cannot write \(outURL.path)") }

let info: [String: Any] = ["path": outURL.path, "format": ext, "width": w, "height": h, "frames": frames]
print(String(data: try! JSONSerialization.data(withJSONObject: info), encoding: .utf8)!)
