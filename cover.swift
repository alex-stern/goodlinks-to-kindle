// Draws an EPUB's cover: title, date, tags, a fractal in the tags' colours, article count and reading time.
//
// Usage: cover OUTPUT.jpg < description.json
//   {"title", "date", "left", "right", "seed", "fonts": folder,
//    "tags": [{"name", "color": "#rrggbb"}, ...]}      most important tag first
//
// The fractal is Newton's method for z^n = 1: every point of the plane falls to one of n answers, and each
// answer is a tag. So there are as many colours as tags listed. `seed` turns and shifts it, so the same
// seed always gives the same picture. Compiled by export.py on first use, like imgconv.swift.

import CoreGraphics
import CoreText
import Foundation
import ImageIO

struct Tag: Decodable { let name: String, color: String }
struct Cover: Decodable { let title, date, left, right, seed, fonts: String; let tags: [Tag] }
typealias RGB = SIMD3<Double>

func fail(_ message: String) -> Never {
    FileHandle.standardError.write((message + "\n").data(using: .utf8)!)
    exit(1)
}

guard CommandLine.arguments.count == 2 else { fail("usage: cover OUTPUT.jpg < description.json") }
guard let cover = try? JSONDecoder().decode(Cover.self, from: FileHandle.standardInput.readDataToEndOfFile()) else {
    fail("unreadable description")
}

// The page is laid out on 900 x 1200 units and drawn larger.
let W = 900.0, H = 1200.0, scale = 4.0 / 3.0
let margin = 62.0, room = W - 2 * margin
let pictureTop = 378.0, pictureBottom = 1112.0  // always the same, whatever the title and tags
let maxTags = 6, tagLines = 2
let ink = RGB(23, 24, 27), soft = RGB(85, 88, 94), white = RGB(255, 255, 255)

let width = Int(W * scale), height = Int(H * scale)
let space = CGColorSpace(name: CGColorSpace.sRGB)!
guard let context = CGContext(data: nil, width: width, height: height, bitsPerComponent: 8, bytesPerRow: width * 4,
                              space: space, bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue),
      let memory = context.data else { fail("no memory for the picture") }

func rgb(_ hex: String) -> RGB {
    let n = Int(hex.dropFirst(), radix: 16) ?? 0x3c5f6b
    return RGB(Double(n >> 16 & 255), Double(n >> 8 & 255), Double(n & 255))
}
func mix(_ a: RGB, _ b: RGB, _ share: Double) -> RGB { a + (b - a) * share }
func cgColor(_ c: RGB) -> CGColor { CGColor(srgbRed: c.x / 255, green: c.y / 255, blue: c.z / 255, alpha: 1) }

// ------------------------------------------------------------------ the picture

/// Numbers that depend only on the seed (a small hash, then a small generator).
struct Random {
    var state: UInt32 = 2_166_136_261
    init(_ seed: String) { for byte in seed.utf8 { state = (state ^ UInt32(byte)) &* 16_777_619 } }
    mutating func next() -> Double {
        state = (state ^ state >> 15) &* (state | 1)
        state ^= state &+ (state ^ state >> 7) &* (state | 61)
        return Double(state ^ state >> 14) / 4_294_967_296
    }
}

func drawFractal(_ tags: [RGB]) {
    var random = Random(cover.seed)
    let turn = random.next() * 2 * .pi, zoom = 1.5 + random.next() * 0.5
    let shiftX = (random.next() - 0.5) * 0.7, shiftY = (random.next() - 0.5) * 0.7

    // One or two answers make a dull picture: one tag gets three shades, two tags take turns.
    let colors: [RGB]
    switch tags.count {
    case 1: colors = [tags[0], mix(tags[0], white, 0.42), mix(tags[0], RGB(8, 10, 30), 0.38)]
    case 2: colors = tags + tags
    default: colors = tags
    }
    let n = colors.count, many = tags.count > 4
    let answers = (0..<n).map { (cos(2 * .pi * Double($0) / Double(n)), sin(2 * .pi * Double($0) / Double(n))) }
    let firstRow = Int(pictureTop * scale), rows = Int(pictureBottom * scale) - firstRow
    let pixels = memory.bindMemory(to: UInt8.self, capacity: width * height * 4)

    func color(column: Double, row: Double) -> RGB {
        let u = (column / Double(width) - 0.5) * zoom + shiftX
        let v = (row / Double(rows) - 0.5) * zoom * Double(rows) / Double(width) + shiftY
        var x = u * cos(turn) - v * sin(turn), y = u * sin(turn) + v * cos(turn)
        var steps = 0, last = 1.0
        while steps < 90 {
            var px = 1.0, py = 0.0  // z^(n-1)
            for _ in 1..<n { (px, py) = (px * x - py * y, px * y + py * x) }
            let fx = px * x - py * y - 1, fy = px * y + py * x
            let dx = Double(n) * px, dy = Double(n) * py, size = max(dx * dx + dy * dy, 1e-9)
            let stepX = (fx * dx + fy * dy) / size, stepY = (fy * dx - fx * dy) / size
            x -= stepX
            y -= stepY
            last = stepX * stepX + stepY * stepY
            if last < 1e-5 { break }
            steps += 1
        }
        let nearest = (0..<n).min { a, b in
            hypot(x - answers[a].0, y - answers[a].1) < hypot(x - answers[b].0, y - answers[b].1)
        }!
        // Lighter where the answer is found quickly, darker near the borders, with soft rings between.
        let slow = Double(steps) + min(1, max(0, 1 + log10(last + 1e-12) / 5))
        let ring = 0.5 + 0.5 * cos(slow * 1.15)
        let light = mix(colors[nearest], white, max(0, 0.34 - slow * 0.035) + ring * 0.10)
        return mix(light, RGB(10, 12, 28), many ? min(0.26, max(0, (slow - 9) * 0.02)) : min(0.6, max(0, (slow - 5) * 0.055)))
    }

    DispatchQueue.concurrentPerform(iterations: rows) { row in
        for column in 0..<width {
            var sum = RGB()  // four points per pixel, for smooth edges
            for (dx, dy) in [(0.25, 0.25), (0.75, 0.25), (0.25, 0.75), (0.75, 0.75)] {
                sum += color(column: Double(column) + dx, row: Double(row) + dy)
            }
            let at = ((firstRow + row) * width + column) * 4
            for i in 0..<3 { pixels[at + i] = UInt8(min(255, max(0, sum[i] / 4))) }
        }
    }
}

// ------------------------------------------------------------------ the text

/// The app's own fonts (variable, so the weight is an axis); a system font if they can't be read.
func font(_ file: String, _ size: Double, weight: Double, fallback: String) -> CTFont {
    let url = URL(fileURLWithPath: cover.fonts).appendingPathComponent(file)
    guard let data = try? Data(contentsOf: url), let base = CTFontManagerCreateFontDescriptorFromData(data as CFData) else {
        return CTFontCreateWithName(fallback as CFString, size, nil)
    }
    let axes = [0x7767_6874: weight, 0x6F70_737A: min(60, max(8, size))]  // "wght", "opsz"
    let varied = CTFontDescriptorCreateCopyWithAttributes(base, [kCTFontVariationAttribute: axes] as CFDictionary)
    return CTFontCreateWithFontDescriptor(varied, size, nil)
}
func serif(_ size: Double, _ weight: Double) -> CTFont { font("SourceSerif4.woff2", size, weight: weight, fallback: "Georgia") }
let tagFont = font("Inter.woff2", 32, weight: 500, fallback: "Helvetica Neue")

func line(_ text: String, _ font: CTFont, _ color: RGB = ink) -> CTLine {
    let attributes = [kCTFontAttributeName: font, kCTForegroundColorAttributeName: cgColor(color)] as CFDictionary
    return CTLineCreateWithAttributedString(CFAttributedStringCreate(nil, text as CFString, attributes)!)
}
func length(_ line: CTLine) -> Double { CTLineGetTypographicBounds(line, nil, nil, nil) }
func draw(_ line: CTLine, x: Double, y: Double) {  // y: the baseline, from the top
    context.textPosition = CGPoint(x: x, y: H - y)
    CTLineDraw(line, context)
}

/// One line as large as fits, or two smaller ones, ending in "…" if even that is too little.
func drawTitle() {
    for size in stride(from: 112.0, through: 84.0, by: -2) {
        let whole = line(cover.title, serif(size, 600))
        if length(whole) <= room {
            draw(whole, x: margin - 3, y: 152)
            return
        }
    }
    let small = serif(74, 600), end = line("…", small)
    let typesetter = CTTypesetterCreateWithAttributedString(
        CFAttributedStringCreate(nil, cover.title as CFString,
                                 [kCTFontAttributeName: small, kCTForegroundColorAttributeName: cgColor(ink)] as CFDictionary)!)
    let all = (cover.title as NSString).length
    let first = CTTypesetterSuggestLineBreak(typesetter, 0, room)
    draw(CTTypesetterCreateLine(typesetter, CFRange(location: 0, length: first)), x: margin - 2, y: 88)
    let rest = CTTypesetterCreateLine(typesetter, CFRange(location: first, length: all - first))
    draw(length(rest) <= room ? rest : CTLineCreateTruncatedLine(rest, room, .end, end) ?? rest, x: margin - 2, y: 164)
}

/// Lists the tags that fit in two lines, then "+2 more". Returns the ones listed.
func drawTags() -> [Tag] {
    var listed = Array(cover.tags.prefix(maxTags))
    while true {
        var x = margin, row = 0
        var places: [(tag: Tag?, line: CTLine, x: Double, row: Int)] = []
        func place(_ tag: Tag?, _ text: CTLine, _ space: Double) {
            if x + space > W - margin && x > margin { (x, row) = (margin, row + 1) }
            places.append((tag, text, x, row))
            x += space + 30
        }
        for tag in listed { let text = line(tag.name, tagFont); place(tag, text, length(text) + 34) }
        let more = cover.tags.count - listed.count
        if more > 0 { let text = line("+\(more) more", tagFont, soft); place(nil, text, length(text)) }
        if row >= tagLines && listed.count > 1 {
            listed.removeLast()
            continue
        }
        for place in places {
            let y = 294 + Double(place.row) * 48
            if let tag = place.tag {
                context.setFillColor(cgColor(rgb(tag.color)))
                context.fill(CGRect(x: place.x, y: H - y - 1, width: 24, height: 24))
            }
            draw(place.line, x: place.x + (place.tag == nil ? 0 : 34), y: y)
        }
        return listed
    }
}

context.setFillColor(cgColor(white))
context.fill(CGRect(x: 0, y: 0, width: width, height: height))
context.scaleBy(x: scale, y: scale)
drawTitle()
draw(line(cover.date, serif(40, 400), soft), x: margin, y: 226)
let listed = drawTags()
drawFractal(listed.isEmpty ? [rgb("#5b7480")] : listed.map { rgb($0.color) })
draw(line(cover.left, serif(36, 400), soft), x: margin, y: 1168)
let right = line(cover.right, serif(36, 400), soft)
draw(right, x: W - margin - length(right), y: 1168)

let output = URL(fileURLWithPath: CommandLine.arguments[1])
guard let image = context.makeImage(),
      let file = CGImageDestinationCreateWithURL(output as CFURL, "public.jpeg" as CFString, 1, nil) else { fail("can't write \(output.path)") }
CGImageDestinationAddImage(file, image, [kCGImageDestinationLossyCompressionQuality: 0.88] as CFDictionary)
guard CGImageDestinationFinalize(file) else { fail("can't write \(output.path)") }
