// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "HandiworkDaemon",
    platforms: [.macOS(.v15)],
    products: [
        .library(name: "HandiworkKit", targets: ["HandiworkKit"]),
        .executable(name: "HandiworkDaemon", targets: ["HandiworkDaemon"]),
    ],
    targets: [
        .target(
            name: "HandiworkKit",
            path: "Sources/HandiworkKit",
            linkerSettings: [
                .linkedFramework("AppKit"),
                .linkedFramework("ApplicationServices"),
                .linkedFramework("ScreenCaptureKit"),
                .linkedFramework("CoreGraphics"),
                .linkedFramework("ImageIO"),
                .linkedFramework("CryptoKit"),
            ]
        ),
        .executableTarget(
            name: "HandiworkDaemon",
            dependencies: ["HandiworkKit"],
            path: "Sources/HandiworkDaemon",
            linkerSettings: [
                .linkedFramework("AppKit"),
                .linkedFramework("Carbon"),
            ]
        ),
        .testTarget(
            name: "HandiworkKitTests",
            dependencies: ["HandiworkKit", "HandiworkDaemon"],
            path: "Tests/HandiworkKitTests"
        ),
    ],
    swiftLanguageModes: [.v6]
)
