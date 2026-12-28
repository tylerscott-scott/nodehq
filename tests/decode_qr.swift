// Independent platform decoder. Print JSON so empty and Unicode strings survive intact.
import Foundation
import Vision

var decoded: [String?] = []
for path in CommandLine.arguments.dropFirst() {
    let request = VNDetectBarcodesRequest()
    request.symbologies = [.qr]
    try VNImageRequestHandler(url: URL(fileURLWithPath: path)).perform([request])
    let results = request.results ?? []
    decoded.append(results.count == 1 ? results[0].payloadStringValue : nil)
}
print(String(decoding: try JSONEncoder().encode(decoded), as: UTF8.self))
