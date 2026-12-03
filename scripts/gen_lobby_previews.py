#!/usr/bin/env python3
"""
Generate lightweight 760x380 real-game 'before' showcase JPGs for the Lobby
before/after wipe comparison card (8 theme hero levels).
Uses macOS Swift CoreGraphics with 1:1 game rendering fidelity:
  - Full level item list (all 90-128 items, exact z-order, rot, flipX, sy)
  - Grounded warm-brown elliptical contact shadows
  - Solid #140d09 thin outline around every sprite
"""
import json, os, re, subprocess, tempfile

ROOT = '/Users/ppjpp/Documents/Gemini-Doc'
HTML_PATH = os.path.join(ROOT, 'index.html')
OUT_DIR = os.path.join(ROOT, 'assets', 'preview')
PRESET_LEVELS = [43, 37, 5, 21, 25, 16, 31, 7]

os.makedirs(OUT_DIR, exist_ok=True)
html = open(HTML_PATH, encoding='utf-8').read()

# Parse ASSETS_SRC
m_assets = re.search(r'const ASSETS_SRC\s*=\s*\{(.*?)\};', html, re.S)
assets = {}
for m in re.finditer(r"(\w+):\s*'([^']+)'", m_assets.group(1)):
    path = m.group(2).split('?')[0]
    assets[m.group(1)] = os.path.join(ROOT, path)

# Parse round sphere keys (getEffectiveSy forces sy=1.0 for spheres)
ROUND_SPHERES = {
    'basketball', 'kg_soccer', 'kg_beachball', 'park_snow_globe', 'toy_gacha', 'toy_gacha_mint'
}

jobs = []
for lvl_id in PRESET_LEVELS:
    m = re.search(rf'\b{lvl_id}:\s*\{{.*?bg:\s*\'([^\']+)\'.*?items:\s*\[(.*?)\]\s*\}}', html, re.S)
    assert m, f"Level {lvl_id} not found"
    bg_key = m.group(1)
    raw_items = re.findall(r'\{[^}]+\}', m.group(2))
    items = []
    for s in raw_items:
        img_m = re.search(r"img:\s*'([^']+)'", s)
        if not img_m:
            continue
        img_k = img_m.group(1)
        if img_k not in assets:
            continue
        x = float(re.search(r'\bx:\s*([-\d.]+)', s).group(1))
        y = float(re.search(r'\by:\s*([-\d.]+)', s).group(1))
        w = float(re.search(r'\bw:\s*([-\d.]+)', s).group(1))
        rot_m = re.search(r'\brot:\s*([-\d.]+)', s)
        z_m = re.search(r'\bz:\s*([-\d.]+)', s)
        sy_m = re.search(r'\bsy:\s*([-\d.]+)', s)
        rot = float(rot_m.group(1)) if rot_m else 0.0
        z = float(z_m.group(1)) if z_m else 0.0
        sy = 1.0 if img_k in ROUND_SPHERES else (float(sy_m.group(1)) if sy_m else 1.0)
        flipX = 'flipX: true' in s
        is_draped = (
            img_k.startswith(('draped_', 'sofa_', 'chair_', 'lounge_', 'camp_draped_', 'camp_hung_', 'l6_'))
            or img_k.endswith('_v2')
            or 'hookX:' in s
            or 'edgeX:' in s
        )
        items.append({
            'path': assets[img_k],
            'x': x, 'y': y, 'w': w, 'rot': rot, 'z': z, 'sy': sy,
            'flipX': flipX, 'draped': is_draped
        })
    items.sort(key=lambda it: it['z'])
    jobs.append({
        'id': lvl_id,
        'bg': assets[bg_key],
        'out': os.path.join(OUT_DIR, f'before_l{lvl_id}.jpg'),
        'items': items
    })

spec_file = tempfile.NamedTemporaryFile(mode='w', suffix='.json', delete=False, encoding='utf-8')
json.dump(jobs, spec_file, ensure_ascii=False)
spec_file.close()

swift_code = r'''
import Foundation
import CoreGraphics
import ImageIO
import UniformTypeIdentifiers

struct ItemSpec: Decodable {
    let path: String
    let x: Double
    let y: Double
    let w: Double
    let rot: Double
    let z: Double
    let sy: Double
    let flipX: Bool
    let draped: Bool
}

struct JobSpec: Decodable {
    let id: Int
    let bg: String
    let out: String
    let items: [ItemSpec]
}

let args = CommandLine.arguments
let specData = try Data(contentsOf: URL(fileURLWithPath: args[1]))
let jobs = try JSONDecoder().decode([JobSpec].self, from: specData)

var imgCache: [String: CGImage] = [:]
var outlinedCache: [String: (CGImage, Double, Double)] = [:]

func loadCGImage(_ path: String) -> CGImage? {
    if let cached = imgCache[path] { return cached }
    guard let src = CGImageSourceCreateWithURL(URL(fileURLWithPath: path) as CFURL, nil),
          let img = CGImageSourceCreateImageAtIndex(src, 0, nil) else { return nil }
    imgCache[path] = img
    return img
}

func getOutlined(_ path: String, _ im: CGImage) -> (CGImage, Double, Double) {
    if let cached = outlinedCache[path] { return cached }
    let w = im.width, h = im.height
    let maxDim = Double(max(w, h))
    let r = max(1.1, min(3.8, maxDim * 0.0092))
    let pad = Int(ceil(r)) + 2
    let cw = w + pad * 2, ch = h + pad * 2
    let cs = CGColorSpaceCreateDeviceRGB()
    let bi = CGImageAlphaInfo.premultipliedLast.rawValue

    // Build hard silhouette
    guard let silCtx = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: w * 4, space: cs, bitmapInfo: bi) else {
        return (im, 0, 0)
    }
    silCtx.draw(im, in: CGRect(x: 0, y: 0, width: w, height: h))
    if let ptr = silCtx.data?.bindMemory(to: UInt8.self, capacity: w * h * 4) {
        for i in stride(from: 0, to: w * h * 4, by: 4) {
            if ptr[i + 3] >= 95 {
                ptr[i] = 20; ptr[i+1] = 13; ptr[i+2] = 9; ptr[i+3] = 255
            } else {
                ptr[i] = 0; ptr[i+1] = 0; ptr[i+2] = 0; ptr[i+3] = 0
            }
        }
    }
    guard let silImg = silCtx.makeImage(),
          let outCtx = CGContext(data: nil, width: cw, height: ch, bitsPerComponent: 8, bytesPerRow: cw * 4, space: cs, bitmapInfo: bi) else {
        return (im, 0, 0)
    }
    let steps = 16
    for i in 0..<steps {
        let a = (Double(i) / Double(steps)) * Double.pi * 2.0
        outCtx.draw(silImg, in: CGRect(x: Double(pad) + cos(a) * r, y: Double(pad) + sin(a) * r, width: Double(w), height: Double(h)))
    }
    for i in 0..<8 {
        let a = (Double(i) / 8.0) * Double.pi * 2.0
        outCtx.draw(silImg, in: CGRect(x: Double(pad) + cos(a) * r * 0.5, y: Double(pad) + sin(a) * r * 0.5, width: Double(w), height: Double(h)))
    }
    outCtx.draw(silImg, in: CGRect(x: Double(pad), y: Double(pad), width: Double(w), height: Double(h)))

    // Solid-clamp dilated outline to eliminate mottling
    if let ptr = outCtx.data?.bindMemory(to: UInt8.self, capacity: cw * ch * 4) {
        for i in stride(from: 0, to: cw * ch * 4, by: 4) {
            if ptr[i + 3] >= 55 {
                ptr[i] = 20; ptr[i+1] = 13; ptr[i+2] = 9; ptr[i+3] = 255
            } else {
                ptr[i] = 0; ptr[i+1] = 0; ptr[i+2] = 0; ptr[i+3] = 0
            }
        }
    }
    outCtx.draw(im, in: CGRect(x: Double(pad), y: Double(pad), width: Double(w), height: Double(h)))
    guard let finalImg = outCtx.makeImage() else { return (im, 0, 0) }
    let res = (finalImg, Double(pad) / Double(w), Double(pad) / Double(h))
    outlinedCache[path] = res
    return res
}

let W = 760, H = 380
let cs = CGColorSpaceCreateDeviceRGB()

for job in jobs {
    guard let bg = loadCGImage(job.bg) else {
        print("ERR missing bg:", job.bg)
        continue
    }
    guard let ctx = CGContext(data: nil, width: W, height: H, bitsPerComponent: 8, bytesPerRow: W * 4, space: cs, bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else { continue }
    ctx.interpolationQuality = .high
    // Draw BG (CGContext origin is bottom-left, so flip Y for standard top-left coords)
    ctx.draw(bg, in: CGRect(x: 0, y: 0, width: W, height: H))

    for it in job.items {
        guard let im = loadCGImage(it.path) else { continue }
        let (outImg, padX, padY) = getOutlined(it.path, im)
        let cx = (it.x / 100.0) * Double(W)
        let cyTop = (it.y / 100.0) * Double(H)
        let cy = Double(H) - cyTop
        let w = (it.w / 100.0) * Double(W)
        let h = w * (Double(im.height) / Double(im.width))

        // Grounded elliptical contact shadow
        if !it.draped {
            let shRx = max(4.0, w * 0.42)
            let shRy = max(2.0, min(h * it.sy * 0.14, 7.5))
            let shY = Double(H) - (cyTop + h * it.sy * 0.42)
            ctx.saveGState()
            ctx.translateBy(x: cx, y: shY)
            ctx.scaleBy(x: 1.0, y: shRy / shRx)
            let colors = [
                CGColor(red: 44/255, green: 26/255, blue: 10/255, alpha: 0.34),
                CGColor(red: 44/255, green: 26/255, blue: 10/255, alpha: 0.16),
                CGColor(red: 44/255, green: 26/255, blue: 10/255, alpha: 0.0)
            ] as CFArray
            if let grad = CGGradient(colorsSpace: cs, colors: colors, locations: [0.0, 0.65, 1.0]) {
                ctx.drawRadialGradient(grad, startCenter: .zero, startRadius: shRx * 0.15, endCenter: .zero, endRadius: shRx, options: [])
            }
            ctx.restoreGState()
        }

        // Draw outlined sprite
        ctx.saveGState()
        ctx.translateBy(x: cx, y: cy)
        // Because CGContext Y points up, clockwise CSS rotation is negative in CG
        ctx.rotate(by: -(it.rot * Double.pi) / 180.0)
        ctx.scaleBy(x: it.flipX ? -1.0 : 1.0, y: it.sy)
        let dw = w * (1.0 + padX * 2.0)
        let dh = h * (1.0 + padY * 2.0)
        if !it.draped {
            ctx.setShadow(offset: CGSize(width: 0, height: -1.6), blur: 2.0, color: CGColor(red: 36/255, green: 20/255, blue: 8/255, alpha: 0.28))
        }
        ctx.draw(outImg, in: CGRect(x: -dw / 2.0, y: -dh / 2.0, width: dw, height: dh))
        ctx.restoreGState()
    }

    if let result = ctx.makeImage(),
       let dest = CGImageDestinationCreateWithURL(URL(fileURLWithPath: job.out) as CFURL, UTType.jpeg.identifier as CFString, 1, nil) {
        CGImageDestinationAddImage(dest, result, [kCGImageDestinationLossyCompressionQuality: 0.86] as CFDictionary)
        CGImageDestinationFinalize(dest)
        let sz = (try? FileManager.default.attributesOfItem(atPath: job.out)[.size] as? Int) ?? 0
        print(String(format: "[OK] L%02d -> %@ (%.1f KB, %d items)", job.id, job.out, Double(sz)/1024.0, job.items.count))
    }
}
'''

swift_file = tempfile.NamedTemporaryFile(mode='w', suffix='.swift', delete=False, encoding='utf-8')
swift_file.write(swift_code)
swift_file.close()

try:
    res = subprocess.run(['swift', swift_file.name, spec_file.name], check=True)
finally:
    os.unlink(swift_file.name)
    os.unlink(spec_file.name)
