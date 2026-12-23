import Foundation
import CoreGraphics
import ImageIO
import Vision

// Persistent stdin/stdout JSON worker for macOS Vision OCR.
// Input (one JSON object per line):
//   {"id": "1", "image_path": "/path/to/img.png", "image_base64": "...", "recognition_level": "accurate"}
// Output (one JSON object per line):
//   {"id": "1", "ok": true, "width": 1280, "height": 720, "latency_ms": 84.2, "lines": [...]}

struct WorkerRequest: Decodable {
    let id: String?
    let image_path: String?
    let image_base64: String?
    let recognition_level: String?
}

struct BBoxDTO: Encodable {
    let x: Double
    let y: Double
    let width: Double
    let height: Double
}

struct TokenBoxDTO: Encodable {
    let start: Int
    let end: Int
    let bbox: BBoxDTO
}

struct LineDTO: Encodable {
    let text: String
    let confidence: Float
    let bbox: BBoxDTO
    let token_boxes: [TokenBoxDTO]
}

struct WorkerResponse: Encodable {
    let id: String?
    let ok: Bool
    let width: Int?
    let height: Int?
    let latency_ms: Double?
    let lines: [LineDTO]?
    let error: String?
}

func makeBBox(_ rect: CGRect) -> BBoxDTO {
    return BBoxDTO(
        x: Double(rect.origin.x),
        y: Double(rect.origin.y),
        width: Double(rect.size.width),
        height: Double(rect.size.height)
    )
}

func loadCGImage(from request: WorkerRequest) throws -> (CGImage, Int, Int) {
    let imageData: Data
    if let b64 = request.image_base64, !b64.isEmpty {
        guard let decoded = Data(base64Encoded: b64) else {
            throw NSError(domain: "GhostGlassVision", code: 1, userInfo: [NSLocalizedDescriptionKey: "Invalid base64 image"])
        }
        imageData = decoded
    } else if let path = request.image_path, !path.isEmpty {
        imageData = try Data(contentsOf: URL(fileURLWithPath: path))
    } else {
        throw NSError(domain: "GhostGlassVision", code: 2, userInfo: [NSLocalizedDescriptionKey: "Missing image_path or image_base64"])
    }

    guard let source = CGImageSourceCreateWithData(imageData as CFData, nil),
          let cgImage = CGImageSourceCreateImageAtIndex(source, 0, nil) else {
        throw NSError(domain: "GhostGlassVision", code: 3, userInfo: [NSLocalizedDescriptionKey: "Failed to decode image"])
    }
    return (cgImage, cgImage.width, cgImage.height)
}

func extractTokenBoxes(candidate: VNRecognizedText, lineText: String) -> [TokenBoxDTO] {
    var result: [TokenBoxDTO] = []
    let nsString = lineText as NSString
    let totalLen = nsString.length
    if totalLen == 0 {
        return result
    }

    // Split on whitespace and punctuation into non-empty spans for tight boundingBox(for:) boxes,
    // and report Unicode scalar offsets so they match Python str indices even with emoji.
    let delimiters = CharacterSet.whitespacesAndNewlines
        .union(CharacterSet(charactersIn: "=\"',;"))

    var idx = 0
    while idx < totalLen {
        // Skip delimiters
        while idx < totalLen {
            let scalar = nsString.character(at: idx)
            if let us = UnicodeScalar(scalar), delimiters.contains(us) {
                idx += 1
            } else {
                break
            }
        }
        let start = idx
        while idx < totalLen {
            let scalar = nsString.character(at: idx)
            if let us = UnicodeScalar(scalar), delimiters.contains(us) {
                break
            }
            idx += 1
        }
        let end = idx
        if end > start {
            let nsRange = NSRange(location: start, length: end - start)
            if let swiftRange = Range(nsRange, in: lineText) {
                if let box = try? candidate.boundingBox(for: swiftRange) {
                    let scalarStart = lineText.unicodeScalars.distance(
                        from: lineText.startIndex, to: swiftRange.lowerBound
                    )
                    let scalarEnd = lineText.unicodeScalars.distance(
                        from: lineText.startIndex, to: swiftRange.upperBound
                    )
                    result.append(
                        TokenBoxDTO(start: scalarStart, end: scalarEnd, bbox: makeBBox(box.boundingBox))
                    )
                }
            }
        }
    }
    return result
}

func process(request: WorkerRequest) -> WorkerResponse {
    let startTime = DispatchTime.now()
    do {
        let (cgImage, width, height) = try loadCGImage(from: request)
        let visionRequest = VNRecognizeTextRequest()
        visionRequest.usesLanguageCorrection = false
        if request.recognition_level == "fast" {
            visionRequest.recognitionLevel = .fast
        } else {
            visionRequest.recognitionLevel = .accurate
        }

        let handler = VNImageRequestHandler(cgImage: cgImage, options: [:])
        try handler.perform([visionRequest])

        var lines: [LineDTO] = []
        if let observations = visionRequest.results {
            for obs in observations {
                guard let top = obs.topCandidates(1).first else { continue }
                let text = top.string
                let tokenBoxes = extractTokenBoxes(candidate: top, lineText: text)
                lines.append(
                    LineDTO(
                        text: text,
                        confidence: top.confidence,
                        bbox: makeBBox(obs.boundingBox),
                        token_boxes: tokenBoxes
                    )
                )
            }
        }

        let elapsedNs = DispatchTime.now().uptimeNanoseconds - startTime.uptimeNanoseconds
        let elapsedMs = Double(elapsedNs) / 1_000_000.0
        return WorkerResponse(
            id: request.id,
            ok: true,
            width: width,
            height: height,
            latency_ms: elapsedMs,
            lines: lines,
            error: nil
        )
    } catch {
        let elapsedNs = DispatchTime.now().uptimeNanoseconds - startTime.uptimeNanoseconds
        let elapsedMs = Double(elapsedNs) / 1_000_000.0
        return WorkerResponse(
            id: request.id,
            ok: false,
            width: nil,
            height: nil,
            latency_ms: elapsedMs,
            lines: nil,
            error: error.localizedDescription
        )
    }
}

let decoder = JSONDecoder()
let encoder = JSONEncoder()

func writeResponse(_ response: WorkerResponse) {
    if let data = try? encoder.encode(response),
       let line = String(data: data, encoding: .utf8) {
        print(line)
        fflush(stdout)
    }
}

while let line = readLine(strippingNewline: true) {
    let trimmed = line.trimmingCharacters(in: .whitespacesAndNewlines)
    if trimmed.isEmpty {
        continue
    }
    guard let data = trimmed.data(using: .utf8) else {
        writeResponse(WorkerResponse(id: nil, ok: false, width: nil, height: nil, latency_ms: nil, lines: nil, error: "Invalid UTF-8"))
        continue
    }
    do {
        let req = try decoder.decode(WorkerRequest.self, from: data)
        let resp = process(request: req)
        writeResponse(resp)
    } catch {
        writeResponse(WorkerResponse(id: nil, ok: false, width: nil, height: nil, latency_ms: nil, lines: nil, error: "Invalid JSON request"))
    }
}
