// swift-tools-version: 5.9

import PackageDescription

let package = Package(
    name: "KidPCMonitor",
    platforms: [
        .macOS(.v12),
    ],
    products: [
        .library(name: "KidPCMonitorCore", targets: ["KidPCMonitorCore"]),
        .executable(name: "kidpc-monitor", targets: ["KidPCMonitor"]),
    ],
    targets: [
        .target(name: "KidPCMonitorCore"),
        .executableTarget(
            name: "KidPCMonitor",
            dependencies: ["KidPCMonitorCore"]
        ),
        .testTarget(
            name: "KidPCMonitorCoreTests",
            dependencies: ["KidPCMonitorCore"]
        ),
    ]
)
