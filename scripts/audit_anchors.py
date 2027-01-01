#!/usr/bin/env python3
"""
《万物归位》空底 4× 折痕/挂钩锚点巡检拼版生成器 (v4.5)
用途：绕过 115 件杂物遮挡，在空底图上直接以 4× 放大渲染全部 90° 折痕搭放件（draped_edge_*）
与折痕红十字线，便于肉眼 1 秒核实每件 90° 裤子/毛毯是否严丝合缝压在家具前缘。
用法：python3 scripts/audit_anchors.py   # 输出 /tmp/audit_edges_empty_4x.jpg
"""
import argparse, os, re, subprocess, tempfile
from pathlib import Path

ap = argparse.ArgumentParser(description="《万物归位》空底 4× 折痕锚点巡检拼版生成器")
ap.add_argument("--levels", type=int, nargs="*", default=[], help="仅渲染指定关卡的 90° 搭边件（默认全部）")
ap.add_argument("--out", default="/tmp/audit_edges_empty_4x.jpg", help="输出拼版路径")
cli_args = ap.parse_args()

ROOT = Path(__file__).resolve().parent.parent
JSC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc"

text = (ROOT / "index.html").read_text(encoding="utf-8")
js = re.search(r"<script>([\s\S]*)</script>", text).group(1)

def extract_const_obj(src, name):
    m = re.search(r"const\s+" + name + r"\s*=\s*\{", src)
    i = m.end() - 1
    depth = 0; in_str = None; esc = False
    while i < len(src):
        ch = src[i]
        if in_str:
            if esc: esc = False
            elif ch == "\\": esc = True
            elif ch == in_str: in_str = None
        else:
            if ch in ("'", '"', "`"): in_str = ch
            elif ch == "{": depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0: return src[m.start():i+1] + ";"
        i += 1
    raise ValueError(name)

dump_js = f"""
{extract_const_obj(js, 'ASSETS_SRC')}
{extract_const_obj(js, 'LEVELS')}
{extract_const_obj(js, 'EDGE_ANCHORS')}
print(JSON.stringify({{assets: ASSETS_SRC, levels: LEVELS, edgeAnchors: EDGE_ANCHORS}}));
"""
with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as tf:
    tf.write(dump_js)
    tmp_js = tf.name
res = subprocess.run([JSC, tmp_js], capture_output=True, text=True, check=True)
os.unlink(tmp_js)
Path("/tmp/edges_data.json").write_text(res.stdout, encoding="utf-8")

swift_code = r'''
import Foundation
import CoreGraphics
import ImageIO
import UniformTypeIdentifiers

let baseDir = CommandLine.arguments[1]
let outPath = CommandLine.arguments[2]
let filterCsv = CommandLine.arguments.count > 3 ? CommandLine.arguments[3] : ""
let filterSet: Set<String> = filterCsv.isEmpty ? [] : Set(filterCsv.split(separator: ",").map(String.init))
let cs = CGColorSpaceCreateDeviceRGB()
let edata = try Data(contentsOf: URL(fileURLWithPath: "/tmp/edges_data.json"))
let root = try JSONSerialization.jsonObject(with: edata) as! [String: Any]
let assets = root["assets"] as! [String: String]
let levels = root["levels"] as! [String: [String: Any]]
let edgeAnchors = root["edgeAnchors"] as! [String: [Any]]

func loadImg(_ key: String) -> CGImage? {
    guard let rel = assets[key] else { return nil }
    let clean = rel.components(separatedBy: "?").first ?? rel
    guard let s = CGImageSourceCreateWithURL(URL(fileURLWithPath: baseDir + "/" + clean) as CFURL, nil) else { return nil }
    return CGImageSourceCreateImageAtIndex(s, 0, nil)
}

struct EdgeItem { let lid: String; let bgKey: String; let it: [String: Any] }
var list: [EdgeItem] = []
for lid in levels.keys.sorted(by: { (Int($0) ?? 0) < (Int($1) ?? 0) }) {
    if !filterSet.isEmpty && !filterSet.contains(lid) { continue }
    guard let lvl = levels[lid], let bgKey = lvl["bg"] as? String, let items = lvl["items"] as? [[String: Any]] else { continue }
    for it in items {
        if let k = it["img"] as? String, k.hasPrefix("draped_edge_") {
            list.append(EdgeItem(lid: lid, bgKey: bgKey, it: it))
        }
    }
}

let cols = 3, rows = max(1, (list.count + cols - 1) / cols)
let cw = 480, ch = 380
let outW = cols * cw, outH = rows * ch
let sheet = CGContext(data: nil, width: outW, height: outH, bitsPerComponent: 8, bytesPerRow: outW * 4, space: cs, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
sheet.setFillColor(red: 0.1, green: 0.1, blue: 0.12, alpha: 1)
sheet.fill(CGRect(x: 0, y: 0, width: outW, height: outH))

for (idx, e) in list.enumerated() {
    guard let bg = loadImg(e.bgKey),
          let k = e.it["img"] as? String,
          let sp = loadImg(k),
          let exPct = (e.it["edgeX"] as? NSNumber)?.doubleValue,
          let eyPct = (e.it["edgeY"] as? NSNumber)?.doubleValue,
          let wPct = (e.it["w"] as? NSNumber)?.doubleValue else { continue }
    let edgeDir = (e.it["edgeDir"] as? String) ?? "/"
    let anc = edgeAnchors[k]!
    let aEx = (anc[0] as! NSNumber).doubleValue
    let aEy = (anc[1] as! NSNumber).doubleValue
    let natDir = anc[2] as! String
    let effFlip = (edgeDir != natDir)
    let anchorX = effFlip ? (1.0 - aEx) : aEx

    let W = bg.width, H = bg.height
    let ctx = CGContext(data: nil, width: W, height: H, bitsPerComponent: 8, bytesPerRow: W * 4, space: cs, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
    ctx.translateBy(x: 0, y: CGFloat(H)); ctx.scaleBy(x: 1, y: -1)
    ctx.saveGState(); ctx.translateBy(x: 0, y: CGFloat(H)); ctx.scaleBy(x: 1, y: -1)
    ctx.draw(bg, in: CGRect(x: 0, y: 0, width: W, height: H)); ctx.restoreGState()

    let drawW = CGFloat(wPct / 100.0) * CGFloat(W)
    let drawH = drawW * CGFloat(sp.height) / CGFloat(sp.width)
    let cx = CGFloat(exPct / 100.0) * CGFloat(W) + CGFloat(0.5 - anchorX) * drawW
    let cy = CGFloat(eyPct / 100.0) * CGFloat(H) + CGFloat(0.5 - aEy) * drawH

    ctx.saveGState()
    ctx.translateBy(x: cx, y: cy)
    if effFlip { ctx.scaleBy(x: -1, y: 1) }
    ctx.scaleBy(x: 1, y: -1)
    ctx.draw(sp, in: CGRect(x: -drawW/2, y: -drawH/2, width: drawW, height: drawH))
    ctx.restoreGState()

    let px = CGFloat(exPct / 100.0) * CGFloat(W), py = CGFloat(eyPct / 100.0) * CGFloat(H)
    ctx.setStrokeColor(red: 1, green: 0.1, blue: 0.1, alpha: 0.95)
    ctx.setLineWidth(2)
    ctx.move(to: CGPoint(x: px - 12, y: py)); ctx.addLine(to: CGPoint(x: px + 12, y: py))
    ctx.move(to: CGPoint(x: px, y: py - 12)); ctx.addLine(to: CGPoint(x: px, y: py + 12))
    ctx.strokePath()

    let rw = 0.22, rh = 0.36
    let rx = max(0, min(1 - rw, exPct / 100.0 - rw / 2))
    let ry = max(0, min(1 - rh, eyPct / 100.0 - rh / 2))
    if let full = ctx.makeImage(),
       let sub = full.cropping(to: CGRect(x: rx * Double(W), y: ry * Double(H), width: rw * Double(W), height: rh * Double(H))) {
        let col = idx % cols, row = idx / cols
        let ox = CGFloat(col * cw), oy = CGFloat(outH - (row + 1) * ch)
        let sc = min(CGFloat(cw - 12) / CGFloat(sub.width), CGFloat(ch - 12) / CGFloat(sub.height))
        let dw = CGFloat(sub.width) * sc, dh = CGFloat(sub.height) * sc
        sheet.draw(sub, in: CGRect(x: ox + (CGFloat(cw) - dw) / 2, y: oy + (CGFloat(ch) - dh) / 2, width: dw, height: dh))
    }
    print("Panel \(idx+1): L\(e.lid) \(e.it["id"]!) edge=(\(exPct), \(eyPct)) dir=\(edgeDir)")
}
if let out = sheet.makeImage(),
   let dest = CGImageDestinationCreateWithURL(URL(fileURLWithPath: outPath) as CFURL, UTType.jpeg.identifier as CFString, 1, nil) {
    CGImageDestinationAddImage(dest, out, [kCGImageDestinationLossyCompressionQuality: 0.92] as CFDictionary)
    CGImageDestinationFinalize(dest)
    print("Saved \(outPath)")
}
'''
with tempfile.NamedTemporaryFile("w", suffix=".swift", delete=False, encoding="utf-8") as sf:
    sf.write(swift_code)
    tmp_sw = sf.name
filter_csv = ",".join(str(x) for x in cli_args.levels)
subprocess.run(["swift", tmp_sw, str(ROOT), cli_args.out, filter_csv], check=True)
os.unlink(tmp_sw)
