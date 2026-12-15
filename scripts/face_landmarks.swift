// Face landmark outlines with Apple Vision (macOS only), for the eye-overlap check in audit.py and export.py --check.
// scripts/vision.py compiles this once into a cache folder outside the skill and runs it; nothing else calls it.
//
//   face_landmarks IMAGE...
//
// Prints one JSON object: {"images": [{"path", "width", "height", "faces": [{"box", "confidence",
// "leftEye", "rightEye", "leftEyebrow", "rightEyebrow", "faceContour"}]}]}. Every box is [x0, y0, x1, y1] and every
// outline a list of [x, y] points, in the image's own pixels with the origin at the top left. An image that cannot be
// read gets "error" instead of "faces".
import Foundation
import Vision
import ImageIO

func points(_ r: VNFaceLandmarkRegion2D?, _ size: CGSize) -> [[Double]] {
    guard let r = r else { return [] }
    return r.pointsInImage(imageSize: size).map { [Double($0.x), Double(size.height - $0.y)] }
}

var out: [[String: Any]] = []
for path in CommandLine.arguments.dropFirst() {
    var rec: [String: Any] = ["path": path]
    guard let src = CGImageSourceCreateWithURL(URL(fileURLWithPath: path) as CFURL, nil),
          let img = CGImageSourceCreateImageAtIndex(src, 0, nil) else {
        rec["error"] = "could not read the image"
        out.append(rec)
        continue
    }
    let size = CGSize(width: img.width, height: img.height)
    rec["width"] = img.width
    rec["height"] = img.height
    let req = VNDetectFaceLandmarksRequest()
    do {
        try VNImageRequestHandler(cgImage: img, options: [:]).perform([req])
        rec["faces"] = (req.results ?? []).map { f -> [String: Any] in
            let b = f.boundingBox
            let box = [b.minX * size.width, (1 - b.maxY) * size.height, b.maxX * size.width, (1 - b.minY) * size.height].map { Double($0) }
            let l = f.landmarks
            return ["box": box, "confidence": Double(f.confidence),
                    "leftEye": points(l?.leftEye, size), "rightEye": points(l?.rightEye, size),
                    "leftEyebrow": points(l?.leftEyebrow, size), "rightEyebrow": points(l?.rightEyebrow, size),
                    "faceContour": points(l?.faceContour, size)]
        }
    } catch {
        rec["error"] = "Vision failed: \(error.localizedDescription)"
    }
    out.append(rec)
}
let data = try! JSONSerialization.data(withJSONObject: ["images": out], options: [])
FileHandle.standardOutput.write(data)
