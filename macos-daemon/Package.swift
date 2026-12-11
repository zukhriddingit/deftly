// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "DeftlyDaemon",
    platforms: [.macOS(.v15)],
    products: [
        .library(name: "DeftlyKit", targets: ["DeftlyKit"]),
        .executable(name: "DeftlyDaemon", targets: ["DeftlyDaemon"]),
    ],
    targets: [
        .target(
            name: "DeftlyKit",
            path: "Sources/DeftlyKit",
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
            name: "DeftlyDaemon",
            dependencies: ["DeftlyKit"],
            path: "Sources/DeftlyDaemon",
            linkerSettings: [
                .linkedFramework("AppKit"),
                .linkedFramework("Carbon"),
            ]
        ),
        .testTarget(
            name: "DeftlyKitTests",
            dependencies: ["DeftlyKit", "DeftlyDaemon"],
            path: "Tests/DeftlyKitTests"
        ),
    ],
    swiftLanguageModes: [.v6]
)
