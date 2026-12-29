// swift-tools-version: 6.0

import PackageDescription

let package = Package(
    name: "nodehq-notch",
    platforms: [
        .macOS(.v14)
    ],
    products: [
        .library(
            name: "NodeHQNotchCore",
            targets: ["NodeHQNotchCore"]
        ),
        .executable(
            name: "nodehq-notch",
            targets: ["nodehq-notch"]
        )
    ],
    targets: [
        .target(
            name: "NodeHQNotchCore",
            path: "Sources/NodeHQNotchCore"
        ),
        .executableTarget(
            name: "nodehq-notch",
            dependencies: ["NodeHQNotchCore"],
            path: "Sources/nodehq-notch"
        ),
        .testTarget(
            name: "NodeHQNotchCoreTests",
            dependencies: ["NodeHQNotchCore", "nodehq-notch"],
            path: "Tests/NodeHQNotchCoreTests"
        )
    ]
)
