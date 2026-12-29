// Vision can write diagnostics to stdout, so keep the JSON in a separate file.
import Foundation
import Vision

let output = URL(fileURLWithPath: CommandLine.arguments[1])
var decoded: [String?] = []
for path in CommandLine.arguments.dropFirst(2) {
    let request = VNDetectBarcodesRequest()
    request.symbologies = [.qr]
    try VNImageRequestHandler(url: URL(fileURLWithPath: path)).perform([request])
    let results = request.results ?? []
    decoded.append(results.count == 1 ? results[0].payloadStringValue : nil)
}
try JSONEncoder().encode(decoded).write(to: output)
